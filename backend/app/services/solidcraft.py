"""Построение и хранение версий CAD-документов через SolidCraft CLI."""

import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import BoundedSemaphore
from typing import Any, Literal, TypedDict, cast
from uuid import UUID, uuid4

from pydantic import BaseModel

from app.core.config import settings
from app.domain.dto.route import RouteDeclarations
from app.domain.engine import axial_route, route_geometry
from app.domain.engine.prismatic_route import Axis
from app.domain.engine.scad_metrics import MeshMeasurements
from app.domain.engine.threaded_turning import CadThread
from app.services import model_pipeline, scad_compiler
from app.services.scad_commands import CadStep, UnsupportedScad, step
from app.services.scad_gear import gear_cad_plan
from app.services.scad_native import translate_scad
from app.services.scad_plate import plate_commands
from app.services.scad_shaft_modules import shaft_module_commands, worm_cad_commands
from app.services.scad_turning import turning_commands
from app.services.step_transfer import compact_planar_step

DOCUMENT_LIMIT = 16 * 1024 * 1024
# Convert Mesh в SolidCraft 0.51.2 отклоняет сетки выше этого лимита.
MESH_TRIANGLE_LIMIT = 50_000
# Редактор перестраивает преобразование при каждой операции. Меньшая сетка
# сокращает время булевых операций на фасетированных телах.
_EDITABLE_MESH_TARGET = 20_000
_MESH_SIMPLIFICATION_MM = (0.005, 0.01, 0.02, 0.035, 0.05)
_COMPLEX_REBUILD_TIMEOUT_S = 180
_COMPLEX_SCAD_ORIGINS = {"scad_gear", "scad_worm"}
# Винтовые фичи редактора: многовитковая резьба и пружины.
_HELICAL_FEATURE_TYPES = ("thread", "coil")
_IMPORTED_GEOMETRY = ("import", "mesh_import", "mesh_convert")
_NATIVE_MODEL_REQUIRED = (
    "Постройте деталь в SolidCraft из параметров, эскизов и CAD-операций."
)
CadOrigin = Literal[
    "native",
    "scad_parametric",
    "scad_gear",
    "scad_worm",
    "scad_step",
    "scad_solid",
    "scad_simplified",
    "scad_mesh",
    "step",
]
_JOBS = BoundedSemaphore(2)
# Пробная модель проверяет, что CLI выполняет команды переноса теми же файлами
# и отчётом, которые читает сервис. Версия при этом не сравнивается с эталоном.
_PROBE_STEPS: list[CadStep] = [
    {
        "command": "solid.cylinder",
        "params": {
            "name": "Cylinder",
            "body_name": "SCAD body 1",
            "base": [0.0, 0.0, 0.0],
            "height": 10.0,
            "radius": 5.0,
        },
    }
]
_VERSION_OUTPUT = re.compile(r"solidcraft-cli\s+(\S+)")


class SolidCraftError(Exception):
    pass


class SolidCraftUnavailable(SolidCraftError):
    pass


def _complex_rebuild_timeout() -> int:
    return max(settings.solidcraft_timeout_s, _COMPLEX_REBUILD_TIMEOUT_S)


def _helical_document(document: str) -> bool:
    """Признак винтовых фич (резьба, пружина) в документе, включая вложенные.

    Перестроение и тесселяция многовитковой винтовой геометрии растут
    сверхлинейно по числу витков, поэтому такие документы получают
    увеличенный бюджет и тесселяцию по хорде.
    """
    try:
        payload = json.loads(document)
    except ValueError:
        return False
    pending: list[object] = [payload]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get("type") in _HELICAL_FEATURE_TYPES:
                return True
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return False


class Revision(BaseModel):
    id: UUID
    owner_id: int
    document: str
    origin: CadOrigin
    source_scad: str | None = None
    source_unchanged: bool = False
    route_declarations: RouteDeclarations | None = None
    route_signatures: dict[str, str] | None = None
    # Версия SolidCraft CLI, построившей документ.
    version: str = ""


@dataclass(frozen=True)
class PublishedRevision:
    revision: Revision
    stl: bytes
    mesh: MeshMeasurements


@dataclass(frozen=True)
class _ScadPlan:
    commands: list[CadStep]
    origin: CadOrigin
    radial_tessellation_mm: float = 0.0


class _Body(TypedDict):
    name: str
    closed: bool
    bbox: dict[str, list[float]]
    volume_mm3: float
    faces: int
    face_types: dict[str, int]


class _Report(TypedDict):
    bodies: list[_Body]
    body_count: int
    total: dict[str, float]


def _binary() -> str:
    if settings.solidcraft_cli_bin:
        configured = Path(settings.solidcraft_cli_bin)
        if configured.is_file():
            return str(configured.resolve())
        raise SolidCraftUnavailable("Проверьте путь APP_SOLIDCRAFT_CLI_BIN.")
    if found := shutil.which("solidcraft-cli"):
        return found
    if sys.platform == "win32":
        for variable, subdir in (
            ("ProgramFiles", "SolidCraft"),
            ("LOCALAPPDATA", "Programs/SolidCraft"),
        ):
            if location := os.getenv(variable):
                candidate = Path(location) / subdir / "solidcraft-cli.exe"
                if candidate.is_file():
                    return str(candidate)
    raise SolidCraftUnavailable("Установите SolidCraft CLI или задайте его путь.")


def _process(
    args: list[str], cwd: Path | None = None, *, timeout_s: int | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=(
                timeout_s if timeout_s is not None else settings.solidcraft_timeout_s
            ),
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        budget = exc.timeout
        suffix = f" ({budget:g} с)" if isinstance(budget, (int, float)) else ""
        raise SolidCraftError(
            f"Перестроение SolidCraft превысило время ожидания{suffix}."
        ) from exc
    except OSError as exc:
        raise SolidCraftUnavailable("Не удалось запустить SolidCraft CLI.") from exc


@lru_cache(maxsize=4)
def _cli_version(binary: str) -> str:
    try:
        result = _process([binary, "--version"])
    except SolidCraftError as exc:
        raise SolidCraftUnavailable(f"SolidCraft CLI не запускается: {exc}") from exc
    match = _VERSION_OUTPUT.search(result.stdout) if result.returncode == 0 else None
    if match is None:
        raise SolidCraftUnavailable("SolidCraft CLI не ответил на запрос версии.")
    return match.group(1)


@contextmanager
def _workdir() -> Iterator[Path]:
    with _JOBS:
        root = (Path(settings.cad_storage_dir) / "jobs").resolve()
        root.mkdir(parents=True, exist_ok=True)
        job = root / uuid4().hex
        job.mkdir()
        try:
            yield job
        finally:
            if job.resolve().parent == root:
                shutil.rmtree(job)


def _execute(
    job: Path, binary: str, *args: str, timeout_s: int | None = None
) -> _Report:
    report = job / "report.json"
    report.unlink(missing_ok=True)
    result = _process(
        [binary, "run", *args, "--json-out", report.name, "--quiet"],
        cwd=job,
        timeout_s=timeout_s,
    )
    if result.returncode:
        message = (result.stderr or result.stdout).strip()
        raise SolidCraftError(message[-1800:] or "SolidCraft не построил модель.")
    # CLI иногда пропускает тело при экспорте и при этом возвращает код 0.
    if "--out" in args and result.stderr.strip():
        raise SolidCraftError(result.stderr.strip()[-1800:])
    try:
        return cast(_Report, json.loads(report.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise SolidCraftError("SolidCraft не вернул метрики модели.") from exc


@lru_cache(maxsize=4)
def _require_supported(binary: str) -> str:
    """Допускает любой CLI, который строит пробную модель, и возвращает его версию.

    Поддержка проверяется на самом CLI, а не по номеру выпуска: подходит и более
    старая, и более новая версия, пока команды переноса и формат отчёта совпадают.
    """
    version = _cli_version(binary)
    # Проверка идёт вне семафора заданий: её вызывает каждое задание.
    with TemporaryDirectory(prefix="qcs-solidcraft-") as folder:
        job = Path(folder)
        try:
            (job / "steps.json").write_text(json.dumps(_PROBE_STEPS), encoding="utf-8")
            report = _execute(
                job,
                binary,
                "steps.json",
                "--param-check",
                "strict",
                "--save",
                "probe.json",
            )
            _document(job, "probe.json")
        except SolidCraftError as exc:
            raise SolidCraftUnavailable(
                f"SolidCraft CLI {version} не подошёл для построения моделей: {exc}"
            ) from exc
    if not _has_closed_bodies(report) or report["body_count"] != 1:
        raise SolidCraftUnavailable(
            f"SolidCraft CLI {version} не построил замкнутое тело пробной модели."
        )
    return version


def _run(job: Path, *args: str, timeout_s: int | None = None) -> _Report:
    binary = _binary()
    _require_supported(binary)
    return _execute(job, binary, *args, timeout_s=timeout_s)


def _validate_document(document: str) -> dict[str, Any]:
    # Ограничение Browser API относится к JSON запроса, включая кавычки и переносы.
    try:
        encoded_size = len(json.dumps({"text": document}, ensure_ascii=False).encode())
        if encoded_size > DOCUMENT_LIMIT:
            raise SolidCraftError("CAD-документ превышает лимит редактора в 16 МБ.")
        payload = json.loads(document)
    except (ValueError, RecursionError) as exc:
        raise SolidCraftError("Не удалось прочитать документ SolidCraft.") from exc
    if (
        not isinstance(payload, dict)
        or not re.fullmatch(r"solidcraft/\d+", str(payload.get("format")))
        or not isinstance(payload.get("features"), list)
        or "commands" in payload
    ):
        raise SolidCraftError("Выберите документ SolidCraft с историей построения.")

    pending: list[object] = [payload]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if value and key in (
                    "external_links",
                    "component_links",
                    "linked_source",
                ):
                    raise SolidCraftError("Включите связанные CAD-файлы в документ.")
                if (
                    key.endswith("path")
                    and isinstance(value, str)
                    and (value == ".." or any(char in value for char in "/\\:\x00"))
                ):
                    raise SolidCraftError("Документ ссылается на внешний файл.")
                if isinstance(value, (dict, list)):
                    pending.append(value)
        elif isinstance(node, list):
            pending.extend(item for item in node if isinstance(item, (dict, list)))
    return payload


def _imported_features(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        feature
        for feature in document["features"]
        if isinstance(feature, dict) and feature.get("type") in _IMPORTED_GEOMETRY
    ]


def _document(job: Path, filename: str) -> str:
    try:
        document = (job / filename).read_text(encoding="utf-8")
    except OSError as exc:
        raise SolidCraftError("SolidCraft не сохранил документ.") from exc
    _validate_document(document)
    return document


def _script(
    job: Path, steps: list[CadStep], *args: str, timeout_s: int | None = None
) -> _Report:
    (job / "steps.json").write_text(json.dumps(steps), encoding="utf-8")
    return _run(
        job, "steps.json", "--param-check", "strict", *args, timeout_s=timeout_s
    )


def _has_closed_bodies(report: _Report) -> bool:
    bodies = report["bodies"]
    return (
        bool(bodies)
        and len(bodies) == report["body_count"]
        and all(
            body["closed"]
            and math.isfinite(body["volume_mm3"])
            and body["volume_mm3"] > 0
            for body in bodies
        )
    )


def _same_geometry(
    source: _Report, imported: _Report, *, radial_tessellation_mm: float = 0.0
) -> bool:
    if not _has_closed_bodies(imported) or not _has_closed_bodies(source):
        return False
    if source["body_count"] != imported["body_count"]:
        return False
    if not math.isclose(
        source["total"]["volume_mm3"],
        imported["total"]["volume_mm3"],
        rel_tol=0.002,
        abs_tol=0.05,
    ):
        return False
    for side, combine in (("min", min), ("max", max)):
        for axis in range(3):
            old = combine(body["bbox"][side][axis] for body in source["bodies"])
            new = combine(body["bbox"][side][axis] for body in imported["bodies"])
            tolerance = max(0.05, radial_tessellation_mm) if axis < 2 else 0.05
            if not math.isclose(old, new, rel_tol=0, abs_tol=tolerance):
                return False
    return True


def _revision_path(revision_id: UUID) -> Path:
    return Path(settings.cad_storage_dir) / f"{revision_id}.json"


def load_revision(revision_id: UUID) -> Revision:
    return Revision.model_validate_json(_revision_path(revision_id).read_bytes())


def _save_revision(revision: Revision) -> None:
    path = _revision_path(revision.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
            pending = Path(file.name)
            file.write(revision.model_dump_json().encode())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


_DECLARATION_FEATURES = {
    "gear": "gear",
    "bore_tolerance": "bore",
    "keyway_tolerance": "keyway",
}


def merge_declarations(
    source: RouteDeclarations | None, manual: RouteDeclarations | None
) -> RouteDeclarations | None:
    if manual is None:
        return source
    values = source.model_dump(exclude_none=True) if source else {}
    return RouteDeclarations.model_validate(
        {**values, **manual.model_dump(exclude_none=True)}
    )


def _route_signatures(stl: bytes, mesh: MeshMeasurements) -> dict[str, str]:
    if not mesh.valid_for_calculation:
        return {}
    triangles, _axis = route_geometry.aligned_triangles(stl, mesh.extents_mm)
    axial = route_geometry.recognize_axial_geometry(triangles)
    if axial is None:
        return {}
    result = {}
    for field, name in _DECLARATION_FEATURES.items():
        feature = getattr(axial, name)
        if feature and (
            digest := route_geometry.face_signature(triangles, feature.faces)
        ):
            result[field] = digest
    return result


def _match_declarations(
    declarations: RouteDeclarations,
    before: dict[str, str],
    after: dict[str, str],
) -> RouteDeclarations:
    return RouteDeclarations.model_validate(
        {
            name: value
            for name, value in declarations.model_dump(exclude_none=True).items()
            if name in before and before[name] == after.get(name)
        }
    )


@lru_cache(maxsize=16)
def _original_signatures(code: str) -> dict[str, str]:
    if not scad_compiler.is_available():
        return {}
    with suppress(scad_compiler.ScadCompileError, scad_compiler.ScadUnavailableError):
        compiled = scad_compiler._compile_cached(code)
        return _route_signatures(
            compiled.stl_bytes, model_pipeline.measure_uploaded_stl(compiled.stl_bytes)
        )
    return {}


def revision_declarations(
    revision: Revision, stl: bytes, mesh: MeshMeasurements
) -> RouteDeclarations | None:
    if revision.route_declarations is not None:
        return revision.route_declarations
    if revision.source_scad is None:
        return None
    declarations = axial_route.declarations_from_scad(revision.source_scad)
    if not declarations.model_dump(exclude_none=True):
        return None
    return _match_declarations(
        declarations,
        _original_signatures(revision.source_scad),
        _route_signatures(stl, mesh),
    )


def load_stl_revision(
    stl_id: UUID, stl: bytes, mesh: MeshMeasurements, manual: RouteDeclarations | None
) -> tuple[Revision | None, RouteDeclarations | None]:
    try:
        revision = load_revision(stl_id)
    except FileNotFoundError:
        return None, manual
    return revision, merge_declarations(
        revision_declarations(revision, stl, mesh), manual
    )


_METRIC_THREAD = re.compile(r"M(\d+(?:[.,]\d+)?)[xX×хХ](\d+(?:[.,]\d+)?)", re.I)


def _positive_mm(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        mm = float(str(value).strip().removesuffix("mm").replace(",", "."))
    except ValueError:
        return None
    return mm if math.isfinite(mm) and mm > 0 else None


def cad_threads(revision: Revision | None) -> tuple[CadThread, ...]:
    if revision is None:
        return ()
    result = []
    features = json.loads(revision.document)["features"]
    geometry_changed = False
    for index, feature in reversed(list(enumerate(features))):
        if not isinstance(feature, dict) or feature.get("suppressed"):
            continue
        if feature.get("type") != "thread":
            geometry_changed = True
            continue
        designation = str(
            feature.get("designation") or feature.get("form") or ""
        ).strip()
        metric = _METRIC_THREAD.fullmatch(designation)
        diameter = _positive_mm(metric[1]) if metric else None
        pitch = (
            _positive_mm(metric[2]) if metric else _positive_mm(feature.get("pitch"))
        )
        raw = feature.get("face")
        point = None
        # A later CAD edit can invalidate the saved face point. Keep the
        # manufacturing requirement and flag the missing setup in that case.
        if not geometry_changed and isinstance(raw, list) and len(raw) == 3:
            try:
                x, y, z = (float(value) for value in raw)
            except (TypeError, ValueError, OverflowError):
                pass
            else:
                if all(math.isfinite(value) for value in (x, y, z)):
                    point = (x, y, z)
        result.append(
            CadThread(
                feature_id=f"cad-thread:{index}",
                designation=designation if metric else designation.upper(),
                point=point,
                diameter_mm=diameter or 0.0,
                pitch_mm=pitch,
                length_mm=_positive_mm(feature.get("length")) or 0.0,
            )
        )
    return tuple(reversed(result))


def stored_threads(stl_id: UUID) -> tuple[CadThread, ...]:
    try:
        revision = load_revision(stl_id)
    except FileNotFoundError:
        return ()
    return cad_threads(revision)


def prismatic_axes(revision: Revision | None) -> tuple[Axis, ...]:
    """Axes of native cylinder features, used only to propose mesh searches."""
    if revision is None:
        return ()
    directions: dict[str, Axis] = {}
    for feature in json.loads(revision.document).get("features", []):
        if feature.get("suppressed"):
            continue
        if feature.get("type") == "cylinder":
            axis = _unit_axis(feature.get("axis"))
            if axis is not None:
                for body in feature.get("body_names", []):
                    directions[body] = axis
        if feature.get("type") != "move":
            continue
        axis = _unit_axis(feature.get("rotate_axis"))
        try:
            angle = math.radians(float(feature.get("angle", 0)))
        except (ValueError, TypeError):
            continue
        if axis is None or not math.isfinite(angle):
            continue
        x, y, z = axis
        cosine, sine = math.cos(angle), math.sin(angle)
        for body in feature.get("bodies", []):
            if body not in directions:
                continue
            a, b, c = directions[body]
            dot = (x * a + y * b + z * c) * (1 - cosine)
            directions[body] = (
                a * cosine + (y * c - z * b) * sine + x * dot,
                b * cosine + (z * a - x * c) * sine + y * dot,
                c * cosine + (x * b - y * a) * sine + z * dot,
            )
    return tuple(dict.fromkeys(directions.values()))[:12]


def _unit_axis(value: object) -> Axis | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    try:
        x, y, z = (float(item) for item in value)
    except (ValueError, TypeError):
        return None
    length = math.hypot(x, y, z)
    if not math.isfinite(length) or length <= 1e-8:
        return None
    return x / length, y / length, z / length


def _stl_triangles(stl: bytes) -> int | None:
    if len(stl) >= 84:
        count = int.from_bytes(stl[80:84], "little")
        if len(stl) == 84 + 50 * count:
            return count
    return None


def _reduce_dense_mesh(stl: bytes, triangles: int) -> bytes | None:
    import manifold3d
    import numpy as np
    import trimesh

    mesh = trimesh.load_mesh(io.BytesIO(stl), file_type="stl")
    if not isinstance(mesh, trimesh.Trimesh) or not mesh.is_volume:
        actual = f"{triangles:,}".replace(",", "\u00a0")
        limit = f"{MESH_TRIANGLE_LIMIT:,}".replace(",", "\u00a0")
        raise SolidCraftError(
            f"В сетке {actual} треугольников при лимите Convert Mesh {limit}. "
            "Для упрощения нужна замкнутая сетка с согласованными гранями."
        )

    solid = manifold3d.Manifold(
        manifold3d.Mesh(
            np.ascontiguousarray(mesh.vertices, dtype=np.float32),
            np.ascontiguousarray(mesh.faces, dtype=np.uint32),
        )
    )
    if solid.status() != manifold3d.Error.NoError:
        return None

    # Manifold ограничивает смещение поверхности заданным допуском в мм.
    # Оригинал остаётся источником расчёта для версии без CAD-правок.
    best: bytes | None = None
    for tolerance in _MESH_SIMPLIFICATION_MM:
        reduced = solid.simplify(tolerance)
        count = reduced.num_tri()
        if not 0 < count <= MESH_TRIANGLE_LIMIT:
            continue
        data = reduced.to_mesh()
        candidate = trimesh.Trimesh(
            vertices=data.vert_properties[:, :3], faces=data.tri_verts, process=False
        )
        if (
            not candidate.is_volume
            or candidate.euler_number != mesh.euler_number
            or not math.isclose(candidate.volume, mesh.volume, rel_tol=0.002)
        ):
            continue
        if best is None or count <= _EDITABLE_MESH_TARGET:
            best = trimesh.exchange.stl.export_stl(candidate)
        if count <= _EDITABLE_MESH_TARGET:
            break
    return best


def _solid_matches(
    source: _Report, imported: _Report, *, radial_tessellation_mm: float = 0.0
) -> bool:
    return _same_geometry(
        source, imported, radial_tessellation_mm=radial_tessellation_mm
    ) and all(not body["face_types"].get("mesh") for body in imported["bodies"])


def _convert_mesh(job: Path, mesh: _Report, source: _Report) -> str | None:
    if _has_closed_bodies(mesh):
        convert = [step("mesh.convert", body=body["name"]) for body in mesh["bodies"]]
        with suppress(SolidCraftError):
            model = _script(job, convert, "--in", "mesh.json", "--save", "solid.json")
            if _solid_matches(source, model):
                return _document(job, "solid.json")
    return None


def _step_from_mesh(job: Path, stl_filename: str, source: _Report) -> str | None:
    if not _has_closed_bodies(source):
        return None
    output = job / "model.step"
    with suppress(SolidCraftError, OSError, UnicodeError, KeyError):
        _script(job, [step("file.stl_to_step", input=stl_filename, output=output.name)])
        if output.stat().st_size >= DOCUMENT_LIMIT:
            compact_planar_step(output)
            if output.stat().st_size >= DOCUMENT_LIMIT:
                return None
        imported = _script(
            job,
            [step("file.insert_step", path=output.name, link=False)],
            "--save",
            "step.json",
        )
        if _solid_matches(source, imported):
            return _document(job, "step.json")
    return None


@lru_cache(maxsize=16)
def _specialized_scad(code: str) -> _ScadPlan | None:
    commands = (
        plate_commands(code) or turning_commands(code) or shaft_module_commands(code)
    )
    if commands:
        return _ScadPlan(commands, "scad_parametric")
    if worm := worm_cad_commands(code):
        return _ScadPlan(worm, "scad_worm")
    if gear := gear_cad_plan(code):
        return _ScadPlan(gear.commands, "scad_gear", gear.radial_tessellation_mm)
    return None


def _import_document(
    job: Path, code: str, stl: bytes, *, allow_legacy_mesh: bool
) -> tuple[str, CadOrigin]:
    (job / "scad.stl").write_bytes(stl)
    insert = [step("file.insert_mesh", path="scad.stl")]
    source = None
    if specialized := _specialized_scad(code):
        complex_shape = specialized.origin in _COMPLEX_SCAD_ORIGINS
        with suppress(SolidCraftError):
            source = _script(job, insert)
            report = _script(
                job,
                specialized.commands,
                "--save",
                "parametric.json",
                timeout_s=_complex_rebuild_timeout() if complex_shape else None,
            )
            if (not complex_shape or report["body_count"] == 1) and _solid_matches(
                source,
                report,
                radial_tessellation_mm=specialized.radial_tessellation_mm,
            ):
                return _document(job, "parametric.json"), specialized.origin

    if not allow_legacy_mesh:
        raise SolidCraftError(
            "Этот SCAD не удалось перенести как параметрическую модель. "
            + _NATIVE_MODEL_REQUIRED
        )
    triangles = _stl_triangles(stl)
    if triangles is None:
        source = source or _script(job, insert)
        triangles = sum(body["faces"] for body in source["bodies"])
    if triangles > MESH_TRIANGLE_LIMIT:
        reduced = _reduce_dense_mesh(stl, triangles)
        if reduced is not None:
            (job / "editor.stl").write_bytes(reduced)
            source = source or _script(job, insert)
            editor = [step("file.insert_mesh", path="editor.stl")]
            with suppress(SolidCraftError):
                mesh = _script(job, editor, "--save", "mesh.json")
                if _same_geometry(source, mesh):
                    if model := _step_from_mesh(job, "editor.stl", source):
                        return model, "scad_step"
                    if model := _convert_mesh(job, mesh, source):
                        return model, "scad_simplified"
        _script(job, insert, "--save", "mesh.json")
        return _document(job, "mesh.json"), "scad_mesh"

    mesh_report = _script(job, insert, "--save", "mesh.json")
    if model := _step_from_mesh(job, "scad.stl", mesh_report):
        return model, "scad_step"
    if model := _convert_mesh(job, mesh_report, mesh_report):
        return model, "scad_solid"
    return _document(job, "mesh.json"), "scad_mesh"


def import_scad_source(
    code: str, owner_id: int, declarations: RouteDeclarations | None = None
) -> Revision:
    scad_compiler._validate_code(code)
    # The shaft adapter preserves the editable count of the keyway pattern.
    if shaft := shaft_module_commands(code):
        plan = _ScadPlan(shaft, "scad_parametric")
    else:
        try:
            plan = _ScadPlan(translate_scad(code), "scad_parametric")
        except UnsupportedScad:
            specialized = _specialized_scad(code)
            if specialized is None:
                raise
            plan = specialized

    complex_shape = plan.origin in _COMPLEX_SCAD_ORIGINS
    with _workdir() as job:
        report = _script(
            job,
            plan.commands,
            "--save",
            "parametric.json",
            timeout_s=_complex_rebuild_timeout() if complex_shape else None,
        )
        if not _has_closed_bodies(report) or (
            complex_shape and report["body_count"] != 1
        ):
            raise SolidCraftError("SCAD не образует замкнутого объёмного тела.")
        document = _document(job, "parametric.json")
        if _imported_features(json.loads(document)) or any(
            body["face_types"].get("mesh") for body in report["bodies"]
        ):
            raise SolidCraftError(
                "SCAD-перенос должен создавать нативные CAD-операции."
            )
    revision = Revision(
        id=uuid4(),
        owner_id=owner_id,
        document=document,
        origin=plan.origin,
        source_scad=code,
        # A direct import has no original calculation geometry to reuse.
        source_unchanged=False,
        route_declarations=merge_declarations(
            axial_route.declarations_from_scad(code), declarations
        ),
        version=_require_supported(_binary()),
    )
    _save_revision(revision)
    return revision


def import_scad(
    code: str,
    stl: bytes,
    owner_id: int,
    declarations: RouteDeclarations | None = None,
    *,
    allow_legacy_mesh: bool = False,
) -> Revision:
    """Rebuild an STL-based revision in the historical format."""
    version = _require_supported(_binary())
    with _workdir() as job:
        document, origin = _import_document(
            job, code, stl, allow_legacy_mesh=allow_legacy_mesh
        )
    inherited = merge_declarations(
        axial_route.declarations_from_scad(code), declarations
    )
    assert inherited is not None
    signatures = {}
    if inherited.model_dump(exclude_none=True):
        with suppress(model_pipeline.StlValidationError):
            signatures = _route_signatures(
                stl, model_pipeline.measure_uploaded_stl(stl)
            )
    revision = Revision(
        id=uuid4(),
        owner_id=owner_id,
        document=document,
        origin=origin,
        source_scad=code,
        source_unchanged=True,
        route_declarations=_match_declarations(inherited, signatures, signatures),
        route_signatures=signatures,
        version=version,
    )
    source_path = _revision_path(revision.id).with_suffix(".stl")
    source_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        source_path.write_bytes(stl)
        _save_revision(revision)
    except OSError:
        source_path.unlink(missing_ok=True)
        raise
    return revision


def step_revision(stl_id: UUID) -> Revision | None:
    """Редактируемая версия модели STEP, если она уже построена."""
    try:
        revision = load_revision(stl_id)
    except FileNotFoundError:
        return None
    return revision if revision.origin == "step" else None


def import_step(
    data: bytes,
    expected_volume_mm3: float,
    expected_bounds_mm: tuple[tuple[float, ...], tuple[float, ...]],
    owner_id: int,
    *,
    revision_id: UUID,
) -> Revision:
    """Строит редактируемую версию модели STEP.

    В редактор передано одно тело в системе координат расчёта, поэтому
    импортированная модель сверяется с измерениями B-Rep исходного импорта
    теми же допусками, что и расчётная сетка.
    """
    version = _require_supported(_binary())
    with _workdir() as job:
        (job / "source.step").write_bytes(data)
        report = _script(
            job,
            [step("file.insert_step", path="source.step", link=False)],
            "--save",
            "step.json",
        )
        if report["body_count"] != 1 or not _has_closed_bodies(report):
            raise SolidCraftError("SolidCraft не построил одно замкнутое тело STEP.")
        body = report["bodies"][0]
        if not math.isclose(
            body["volume_mm3"], expected_volume_mm3, rel_tol=0.005
        ) or any(
            not math.isclose(actual, exact, rel_tol=0, abs_tol=0.05)
            for side, bound in zip(("min", "max"), expected_bounds_mm, strict=True)
            for actual, exact in zip(body["bbox"][side], bound, strict=True)
        ):
            raise SolidCraftError(
                "SolidCraft построил тело STEP, которое расходится "
                "с измерениями импорта."
            )
        document = _document(job, "step.json")
    revision = Revision(
        id=revision_id,
        owner_id=owner_id,
        document=document,
        origin="step",
        # Без CAD-правок расчёт продолжает использовать исходную сетку STEP.
        source_unchanged=True,
        version=version,
    )
    _save_revision(revision)
    return revision


def _export_stl(
    document: str, *, timeout_s: int | None
) -> tuple[bytes, MeshMeasurements]:
    helical = _helical_document(document)
    if helical:
        # Тесселяция по умолчанию доводит кривые грани до минимального угла
        # 25° (режим «shaped»): на гранях витков резьбы мелких шагов размер
        # сетки и время экспорта растут сверхлинейно — модельная резьба
        # M30x0,5 на 30 мм (60 витков) не перестраивалась и за 10 минут.
        # Тесселяция по хорде держит прежний допуск качества и укладывает
        # ту же модель примерно в 20 секунд; бюджет берётся как у сложных
        # винтовых форм SCAD.
        timeout_s = max(timeout_s or 0, _complex_rebuild_timeout())
    with _workdir() as job:
        (job / "model.json").write_text(document, encoding="utf-8")
        report = _run(
            job,
            "--in",
            "model.json",
            "--out",
            "part.stl",
            *(("--curved-faces", "chord") if helical else ()),
            timeout_s=timeout_s,
        )
        if report["body_count"] != 1 or not _has_closed_bodies(report):
            raise SolidCraftError("Для расчёта оставьте одно замкнутое тело.")
        stl_path = job / "part.stl"
        if not stl_path.is_file():
            raise SolidCraftError("SolidCraft не выпустил STL для расчёта.")
        if stl_path.stat().st_size > settings.scad_max_stl_mb * 1024 * 1024:
            raise SolidCraftError(f"STL больше лимита {settings.scad_max_stl_mb} МБ.")
        stl = stl_path.read_bytes()

    try:
        mesh = model_pipeline.measure_uploaded_stl(stl)
    except model_pipeline.StlValidationError as exc:
        raise SolidCraftError(str(exc)) from exc
    if not mesh.valid_for_calculation or not math.isclose(
        mesh.volume_mm3, report["total"]["volume_mm3"], rel_tol=0.002
    ):
        raise SolidCraftError("Сетка STL не прошла сверку с CAD-моделью.")
    return stl, mesh


def _previous_stl(parent: Revision) -> tuple[bytes, MeshMeasurements] | None:
    for path in (
        _revision_path(parent.id).with_suffix(".stl"),
        model_pipeline.stored_stl_path(parent.id),
    ):
        with suppress(FileNotFoundError, model_pipeline.StlValidationError):
            stl = path.read_bytes()
            mesh = model_pipeline.measure_uploaded_stl(stl)
            if mesh.valid_for_calculation:
                return stl, mesh
    return None


def publish(
    document: str,
    owner_id: int,
    parent: Revision | None,
    declarations: RouteDeclarations | None = None,
) -> PublishedRevision:
    payload = _validate_document(document)
    previous = json.loads(parent.document) if parent is not None else None
    unchanged = payload == previous
    previous_imports = _imported_features(previous) if previous is not None else []
    if any(feature not in previous_imports for feature in _imported_features(payload)):
        raise SolidCraftError(
            "Новая импортированная геометрия не допускается при передаче в расчёт. "
            + _NATIVE_MODEL_REQUIRED
        )
    complex_source = parent is not None and parent.origin in _COMPLEX_SCAD_ORIGINS
    timeout_s = _complex_rebuild_timeout() if complex_source else None
    # Винтовая геометрия уже проверена при импорте. Если история та же,
    # расчёт может использовать сохранённую сетку без перестроения.
    # Модель STEP без CAD-правок тоже не перестраивается: остаётся исходный импорт.
    saved = (
        _previous_stl(parent)
        if unchanged
        and parent is not None
        and (complex_source or parent.origin == "step")
        else None
    )
    if saved is None:
        stl, mesh = _export_stl(document, timeout_s=timeout_s)
        if unchanged and parent is not None:
            stl, mesh = _previous_stl(parent) or (stl, mesh)
    else:
        stl, mesh = saved
    inherited = parent.route_declarations if parent else None
    before = parent.route_signatures if parent else None
    if parent is not None and (inherited is None or declarations is not None):
        with suppress(FileNotFoundError, model_pipeline.StlValidationError):
            previous_stl = model_pipeline.stored_stl_path(parent.id).read_bytes()
            previous_mesh = model_pipeline.measure_uploaded_stl(previous_stl)
            inherited = revision_declarations(parent, previous_stl, previous_mesh)
            if not before:
                before = _route_signatures(previous_stl, previous_mesh)
        if inherited is None and parent.source_scad:
            inherited = axial_route.declarations_from_scad(parent.source_scad)
            before = _original_signatures(parent.source_scad)
    inherited = merge_declarations(inherited, declarations)
    after = before if unchanged and before is not None else None
    if inherited and inherited.model_dump(exclude_none=True):
        after = after if after is not None else _route_signatures(stl, mesh)
        if parent is not None and before is None:
            if unchanged:
                before = after
            else:
                # Direct SCAD import persists a timeline. Establish the baseline
                # when a calculation actually needs signatures from an STL.
                with suppress(SolidCraftError):
                    prev_stl, prev_mesh = _export_stl(
                        parent.document, timeout_s=timeout_s
                    )
                    before = _route_signatures(prev_stl, prev_mesh)
        inherited = _match_declarations(inherited, before or {}, after)

    revision = Revision(
        id=uuid4(),
        owner_id=owner_id,
        document=document,
        origin=parent.origin if parent else "native",
        source_scad=parent.source_scad if parent else None,
        source_unchanged=unchanged and parent is not None and parent.source_unchanged,
        route_declarations=inherited or RouteDeclarations(),
        route_signatures=after,
        # Без перестроения документ остаётся собранным прежним CLI.
        version=(
            parent.version
            if saved is not None and parent is not None
            else _require_supported(_binary())
        ),
    )
    stored_stl = model_pipeline.stl_storage_path(revision.id)
    stored_stl.parent.mkdir(parents=True, exist_ok=True)
    try:
        stored_stl.write_bytes(stl)
        _save_revision(revision)
    except OSError:
        stored_stl.unlink(missing_ok=True)
        raise
    return PublishedRevision(revision, stl, mesh)
