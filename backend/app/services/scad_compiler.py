"""Компиляция SCAD-кода в STL и измерение сетки (инфраструктура).

Блокирующий I/O (subprocess openscad, парсинг STL) выносится из потока
события через asyncio.to_thread. Домен получает только чистые метрики
(app.domain.engine.scad_metrics.MeshMeasurements).

Порядок поиска бинарника: APP_OPENSCAD_BIN -> backend/vendor/openscad-*
(ставится scripts/download_openscad.ps1) -> PATH -> Program Files.
"""

import asyncio
import hashlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.domain.engine.scad_metrics import MeshMeasurements

_CREATE_NO_WINDOW = 0x08000000
_STDERR_TAIL_CHARS = 500

# include/use/import/surface тянут внешние файлы — изоляция ФС сервера
_FILE_IO_PATTERN = re.compile(
    r"(^\s*(include|use)\s*<)|(\b(import|surface)\s*\()", re.MULTILINE
)
# Этап 1: явный $fn в коде (кастомайзер) — приоритет над -D инъекции
_FN_PATTERN = re.compile(r"\$fn\s*=\s*(\d+)")
# P1 (План улучшений, 4.2): параллельных процессов OpenSCAD на сервер
_COMPILE_SEMAPHORE = asyncio.Semaphore(settings.scad_max_parallel)


class ScadUnavailableError(Exception):
    """Бинарник OpenSCAD не найден или SCAD-режим выключен конфигом."""


class ScadCompileError(Exception):
    """Код отклонён санитизацией либо компиляция завершилась ошибкой."""


@dataclass(frozen=True)
class CompiledStl:
    code_hash: str
    stl_bytes: bytes
    compile_ms: int


@lru_cache(maxsize=1)
def resolve_openscad_binary() -> str | None:
    """Автопоиск бинарника; результат кэшируется на процесс."""
    candidates: list[str] = []
    if settings.openscad_bin:
        candidates.append(settings.openscad_bin)
    # backend/vendor/openscad-<version>/ — новейшая версия первой
    vendor_root = Path(__file__).resolve().parents[2] / "vendor"
    if vendor_root.is_dir():
        names = (
            ["openscad.com", "openscad.exe"]
            if sys.platform == "win32"
            else ["openscad"]
        )
        for entry in sorted(vendor_root.glob("openscad-*"), reverse=True):
            candidates.extend(str(entry / name) for name in names)
    for name in ("openscad", "openscad.com"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if sys.platform == "win32":
        candidates.append(r"C:\Program Files\OpenSCAD\openscad.com")
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def is_available() -> bool:
    """Capability-флаг для /scad/capability и скрытия SCAD-режимов фронтом."""
    return settings.openscad_enabled and resolve_openscad_binary() is not None


def _validate_code(code: str, *, allow_server_import: bool = False) -> None:
    if not code.strip():
        raise ScadCompileError("Пустой scad_code")
    size = len(code.encode("utf-8"))
    if size > settings.scad_max_code_bytes:
        raise ScadCompileError(
            f"Код SCAD {size} байт превышает лимит {settings.scad_max_code_bytes}"
        )
    if settings.scad_block_file_io:
        candidate = code
        if allow_server_import:
            # Серверный import из хранилища вырезаем перед проверкой:
            # разрешён ТОЛЬКО абсолютный путь внутри stl_storage_dir
            # (обёртку wrap_stl_import формирует model_pipeline; чей-либо
            # другой import(...) с convexity=10 остаётся запрещённым)
            root = Path(settings.stl_storage_dir).resolve().as_posix()
            allowed_import = re.compile(
                rf'import\("{re.escape(root)}/[^"/]+",\s*convexity=10\);'
            )
            candidate = allowed_import.sub("", code)
        if _FILE_IO_PATTERN.search(candidate):
            raise ScadCompileError("include/use/import/surface запрещены в scad_code")


@lru_cache(maxsize=4)
def _backend_flags(binary: str) -> tuple[str, ...]:
    """Флаг ядра рендера: сборки >=2024 получают --backend=Manifold
    (CGAL 2021.01 рендерит реальные детали минутами, Manifold — секунды)."""
    try:
        if sys.platform == "win32":
            proc = subprocess.run(  # noqa: S603
                [binary, "--version"],
                capture_output=True,
                timeout=10,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            proc = subprocess.run(  # noqa: S603
                [binary, "--version"],
                capture_output=True,
                timeout=10,
            )
        output = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    except (subprocess.TimeoutExpired, OSError):
        return ()
    match = re.search(r"20\d{2}", output)
    if match and int(match.group(0)) >= 2024:
        return ("--backend=Manifold",)
    return ()


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Убивает процесс-дерево: на Windows потомки держат дескрипторы
    stdout/stderr родителя и переживают proc.kill()."""
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603 — служебный вызов taskkill
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            creationflags=_CREATE_NO_WINDOW,
        )
    else:
        proc.kill()


def _explicit_fn_max(code: str) -> int | None:
    """Максимальный явный $fn в коде; None — присвоений нет."""
    values = [int(value) for value in _FN_PATTERN.findall(code)]
    return max(values) if values else None


def _compile_sync(
    code: str, *, allow_server_import: bool = False, allow_empty: bool = False
) -> CompiledStl:
    _validate_code(code, allow_server_import=allow_server_import)
    binary = resolve_openscad_binary()
    if binary is None:
        raise ScadUnavailableError(
            "Бинарник OpenSCAD не найден (APP_OPENSCAD_BIN, backend/vendor, "
            "PATH, Program Files); выполните scripts/download_openscad.ps1"
        )
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
    with tempfile.TemporaryDirectory(prefix="qcs-scad-") as tmp:
        tmp_dir = Path(tmp)
        scad_path = tmp_dir / "part.scad"
        stl_path = tmp_dir / "part.stl"
        err_path = tmp_dir / "stderr.log"
        scad_path.write_text(code, encoding="utf-8")
        command = [
            binary,
            *_backend_flags(binary),
            # CLI по умолчанию выгружает ASCII STL (~660 байт/фасет) — в ~6.5×
            # тяжелее бинарного (50 байт/фасет) при той же сетке; без binstl
            # лимит APP_SCAD_MAX_STL_MB срабатывает на текстовый объём, а не на
            # сложность модели. Обе vendor-сборки (2021.01 и 2026.11) поддерживают.
            "--export-format",
            "binstl",
        ]
        # Этап 1: тесселяция $fn=64 исключает занижение объёма/массы тел
        # вращения на 3–8%; явное значение в коде выше 64 не переопределяем
        explicit_fn = _explicit_fn_max(code)
        if explicit_fn is None or explicit_fn <= 64:
            command += ["-D", "$fn=64"]
        command += ["-o", str(stl_path), str(scad_path)]
        popen_kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            popen_kwargs["start_new_session"] = True
        # stderr в файл, не в pipe: после kill дерева нечему «висеть» на чтении
        started = time.perf_counter()
        with open(err_path, "wb") as err_file:
            proc = subprocess.Popen(  # noqa: S603 — путь из доверенного конфига
                command, stdout=err_file, stderr=err_file, **popen_kwargs
            )
            try:
                returncode = proc.wait(timeout=settings.openscad_timeout_s)
            except subprocess.TimeoutExpired as exc:
                _kill_tree(proc)
                proc.wait(timeout=10)
                raise ScadCompileError(
                    f"Компиляция OpenSCAD превысила {settings.openscad_timeout_s} с "
                    "— упростите модель (снизьте $fn, меньше булевых операций) "
                    "или увеличьте APP_OPENSCAD_TIMEOUT_S"
                ) from exc
        compile_ms = int((time.perf_counter() - started) * 1000)
        stderr = err_path.read_bytes().decode("utf-8", "replace").strip()
        if returncode != 0 or not stl_path.is_file():
            if allow_empty and stderr.endswith("Current top level object is empty."):
                # Заголовок бинарного STL и нулевое число треугольников.
                stl_bytes = bytes(84)
            else:
                detail = stderr[-_STDERR_TAIL_CHARS:] if stderr else "без вывода stderr"
                raise ScadCompileError(f"Ошибка компиляции OpenSCAD: {detail}")
        else:
            stl_bytes = stl_path.read_bytes()
    if len(stl_bytes) > settings.scad_max_stl_mb * 1024 * 1024:
        raise ScadCompileError(
            f"STL больше лимита {settings.scad_max_stl_mb} МБ — снизьте "
            "$fn (обычно достаточно 72–256) или $fs, сократите число "
            "булевых операций; лимит меняется APP_SCAD_MAX_STL_MB"
        )
    return CompiledStl(code_hash=code_hash, stl_bytes=stl_bytes, compile_ms=compile_ms)


@lru_cache(maxsize=32)
def _compile_cached(
    code: str, allow_server_import: bool = False, allow_empty: bool = False
) -> CompiledStl:
    """LRU по тексту кода: поворот ползунка Customizer бьёт в кэш.
    allow_server_import детерминирован источником кода (model_stl_id),
    поэтому смешение флагов на одном коде невозможно."""
    return _compile_sync(
        code, allow_server_import=allow_server_import, allow_empty=allow_empty
    )


def _measure_radial_section(
    mesh: Any,
) -> tuple[float | None, tuple[float, float, float] | None]:
    """CV радиуса внешних контуров в сечениях поперёк оси симметрии.

    Круг (тело вращения) ≈ 0.006 даже при $fn=24; квадрат 0.197, гексагон
    0.094 — плотность сетки не влияет (сечение, а не вершины). None —
    корпусная деталь без равной пары моментов, либо сечение не построилось.

    Ось: symmetry_axis; если детектор симметрии ничего не нашёл (шумные
    CAD-сетки), кандидат — ось с «выбивающимся» моментом инерции при
    равной паре остальных (квадратная призма с центральным отверстием).
    """
    try:
        import numpy as np

        axis = mesh.symmetry_axis
        if axis is None:
            comps = np.asarray(mesh.principal_inertia_components, dtype=float)
            if comps.shape != (3,):
                return None, None
            order = np.argsort(comps)
            sorted_c = comps[order]
            base = max(float(sorted_c[1]), 1e-9)
            pair_diff = (
                min(
                    abs(float(sorted_c[0] - sorted_c[1])),
                    abs(float(sorted_c[1] - sorted_c[2])),
                )
                / base
            )
            if pair_diff >= 0.04:
                return None, None  # нет подходящего осевого кандидата
            spread = [
                abs(
                    float(sorted_c[i])
                    - (float(sorted_c[(i + 1) % 3]) + float(sorted_c[(i + 2) % 3]))
                    / 2.0
                )
                for i in range(3)
            ]
            distinct = int(order[int(np.argmax(spread))])
            vectors = np.asarray(mesh.principal_inertia_vectors, dtype=float)
            if vectors.shape != (3, 3):
                return None, None
            axis = vectors[distinct]
        axis_vec = np.array(axis, dtype=float, copy=True)
        axis_vec /= np.linalg.norm(axis_vec)
        origin = mesh.bounds.mean(axis=0)
        vertices = mesh.vertices - origin
        axial = vertices @ axis_vec
        start, end = float(axial.min()), float(axial.max())
        radius_squared = float(np.max(np.sum(vertices * vertices, axis=1) - axial**2))
        heights = [0.0]
        if end - start >= 4 * np.sqrt(max(0.0, radius_squared)):
            # Паз или окно меняет несколько сечений. Форму длинной детали
            # определяем по преобладающему внешнему профилю вдоль её оси.
            heights = [start + (end - start) * t for t in (0.2, 0.35, 0.5, 0.65, 0.8)]
        variations = []
        for height in heights:
            section = mesh.section(
                plane_origin=origin + axis_vec * height, plane_normal=axis_vec
            )
            if section is None:
                continue
            planar, _transform = section.to_2D()
            polygons = planar.polygons_full
            if not polygons:
                continue
            outer = max(polygons, key=lambda poly: abs(poly.area))
            coords = np.asarray(outer.exterior.coords)
            lengths = np.linalg.norm(np.diff(coords, axis=0), axis=1)
            arclength = np.r_[0.0, np.cumsum(lengths)]
            samples = np.linspace(0.0, arclength[-1], 128, endpoint=False)
            points = np.column_stack(
                [np.interp(samples, arclength, dimension) for dimension in coords.T]
            )
            radii = np.linalg.norm(points - points.mean(axis=0), axis=1)
            mean_radius = float(radii.mean())
            if mean_radius > 1e-9:
                variations.append(float(radii.std()) / mean_radius)
        if variations:
            return float(np.median(variations)), (
                float(axis_vec[0]),
                float(axis_vec[1]),
                float(axis_vec[2]),
            )
        return None, None
    except Exception:  # noqa: BLE001 — shapely/networkx/rtree опциональны
        return None, None


def _enclosing_diameters(mesh: Any) -> tuple[float, float, float]:
    import numpy as np

    offsets = mesh.vertices - mesh.bounds.mean(axis=0)
    squared = offsets * offsets

    def diameter(i: int, j: int) -> float:
        return float(2.0 * np.sqrt(np.max(squared[:, i] + squared[:, j])))

    return diameter(1, 2), diameter(0, 2), diameter(0, 1)


def _measure_sync(stl_bytes: bytes, *, allow_empty: bool = False) -> MeshMeasurements:
    import trimesh

    mesh = trimesh.load_mesh(io.BytesIO(stl_bytes), file_type="stl")
    if isinstance(mesh, trimesh.Scene):
        mesh = mesh.dump(concatenate=True)
    if mesh is None or len(mesh.faces) == 0:
        # Пустое пересечение у фичи-модификатора — легальный результат
        # Delta-конвейера (фича не задела деталь), поэтому allow_empty
        # возвращает нулевые метрики вместо ошибки.
        if allow_empty:
            return MeshMeasurements(
                extents_mm=(0.0, 0.0, 0.0),
                volume_mm3=0.0,
                area_mm2=0.0,
                principal_inertia=(0.0, 0.0, 0.0),
                is_watertight=False,
            )
        raise ScadCompileError("Пустой меш: модель не содержит геометрии")
    extents = mesh.extents
    try:
        # Вырожденные сетки (нулевой объём и т.п.) не имеют инерции
        inertia = tuple(float(c) for c in mesh.principal_inertia_components)
    except Exception:  # noqa: BLE001 — trimesh бросает разнотипные ошибки
        inertia = (0.0, 0.0, 0.0)
    cv, axis = _measure_radial_section(mesh)
    return MeshMeasurements(
        extents_mm=(float(extents[0]), float(extents[1]), float(extents[2])),
        volume_mm3=abs(float(mesh.volume)),
        area_mm2=float(mesh.area),
        principal_inertia=(inertia[0], inertia[1], inertia[2]),
        is_watertight=bool(mesh.is_watertight),
        radial_section_cv=cv,
        section_axis_xyz=axis,
        enclosing_diameters_mm=_enclosing_diameters(mesh),
    )


async def compile_and_measure(
    code: str,
    *,
    allow_empty: bool = False,
    allow_server_import: bool = False,
) -> tuple[CompiledStl, MeshMeasurements]:
    """Компилирует код и мерит STL; блокирущие шаги — в рабочем потоке.

    P1 (План улучшений, 4.2): семафор ограничивает ПАРАЛЛЕЛЬНЫЕ процессы
    OpenSCAD (между пользователями) — внутри одного запроса компиляции и
    так последовательны. Кеш-хит под семафором удерживается микросекунды.
    """
    async with _COMPILE_SEMAPHORE:
        compiled = await asyncio.to_thread(
            _compile_cached,
            code,
            allow_server_import=allow_server_import,
            allow_empty=allow_empty,
        )
    measurements = await asyncio.to_thread(
        _measure_sync, compiled.stl_bytes, allow_empty=allow_empty
    )
    return compiled, measurements
