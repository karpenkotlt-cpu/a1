"""Оркестрация 3-стадийного Delta-конвейера MODEL-режима (инфраструктура).

Стадии (план «замены шаблонов на модели», раздел 1):
- S0 «заготовка» — считается аналитически в домене (feature_pipeline);
- S1 «база» — компиляция scad_code (или import() загруженного STL, M3)
  в STL-сетку: объём/площадь/габариты/моменты инерции;
- S2 «фичи» — для каждой CSG-фичи intersection() даёт ТОЧНЫЙ объём
  вырезанного металла (даже когда отверстие входит в наклонную стенку);
  финальная difference()-сетка — v_net детали со всеми вырезами.

Все компиляции идут через LRU-кэш scad_compiler (hash кода), поэтому
лестница тиражей и повторные расчёты не перекомпилируют одно и то же.
"""

import asyncio
import hashlib
import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4

from app.core.config import settings
from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CsgFeatureDTO,
    ProfileZoneDTO,
    SurfaceTagDTO,
)
from app.domain.engine import feature_pipeline
from app.domain.engine.feature_pipeline import FeatureCut
from app.domain.engine.scad_metrics import MeshMeasurements
from app.services import scad_compiler


class ModelPipelineError(Exception):
    """MODEL-режим недоступен (нет источника/бинарника) или модель невалидна."""


@dataclass(frozen=True)
class ModelPipelineResult:
    base: MeshMeasurements
    final: MeshMeasurements
    cuts: dict[str, FeatureCut]
    base_stl: bytes


def stl_storage_path(stl_id: UUID, *, saved: bool = False) -> Path:
    """Серверный путь STL из хранилища; защита от выхода за его границы."""
    root = Path(settings.stl_storage_dir).resolve()
    filename = f"quote-{stl_id}.stl" if saved else f"{stl_id}.stl"
    candidate = (root / filename).resolve()
    if not candidate.is_relative_to(root):
        raise ModelPipelineError("STL-путь вне хранилища")
    return candidate


def stored_stl_path(stl_id: UUID) -> Path:
    saved = stl_storage_path(stl_id, saved=True)
    return saved if saved.is_file() else stl_storage_path(stl_id)


def preserve_uploaded_stl(stl_id: UUID, revision_sha256: str | None = None) -> None:
    """Закрепляет файл модели за сохранённым расчётом."""
    saved = stl_storage_path(stl_id, saved=True)
    temporary: Path | None = None
    try:
        if saved.is_file():
            if revision_sha256 is not None:
                with saved.open("rb") as source:
                    if (
                        hashlib.file_digest(source, "sha256").hexdigest()
                        != revision_sha256
                    ):
                        raise ModelPipelineError("Сохранённая ревизия STL изменилась.")
            return
        with (
            stl_storage_path(stl_id).open("rb") as source,
            NamedTemporaryFile(
                dir=saved.parent, suffix=".tmp", delete=False
            ) as snapshot,
        ):
            temporary = Path(snapshot.name)
            shutil.copyfileobj(source, snapshot)
            if revision_sha256 is not None:
                snapshot.flush()
                snapshot.seek(0)
                if (
                    hashlib.file_digest(snapshot, "sha256").hexdigest()
                    != revision_sha256
                ):
                    raise ModelPipelineError(
                        "Ревизия STL изменилась. Повторите расчёт."
                    )
        temporary.replace(saved)
    except FileNotFoundError as exc:
        if revision_sha256 is not None or not saved.is_file():
            raise ModelPipelineError("STL не найден. Загрузите модель снова.") from exc
    except OSError as exc:
        if revision_sha256 is not None or not saved.is_file():
            raise ModelPipelineError(
                "Не удалось сохранить файл STL для расчёта."
            ) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def wrap_stl_import(stl_id: UUID) -> str:
    """import() подставляется ТОЛЬКО здесь по серверному пути из хранилища —
    пользовательский код с import() по-прежнему отвергается санитайзером.

    as_posix(): бэкслеш в SCAD-строке — escape-последовательность,
    абсолютный путь с прямыми слешами OpenSCAD на Windows принимает.
    """
    return f'import("{stored_stl_path(stl_id).as_posix()}", convexity=10);'


def base_scad_code(request: CalculateRequestDTO) -> str:
    """SCAD-код базовой модели: пользовательский код или import() STL (M3)."""
    if request.scad_code:
        return request.scad_code
    if request.model_stl_id is not None:
        return wrap_stl_import(request.model_stl_id)
    raise ModelPipelineError(
        "MODEL-режим требует scad_code или model_stl_id (валидация DTO)"
    )


def feature_scad_block(feature: CsgFeatureDTO) -> str:
    """SCAD-блок одной фичи: primitive (whitelist) + размещение + массив."""
    tx, ty, tz = feature.translate_xyz
    rx, ry, rz = feature.rotate_xyz
    single = (
        f"translate([{tx}, {ty}, {tz}]) rotate([{rx}, {ry}, {rz}]) {feature.primitive};"
    )
    count = feature.pattern_count
    if count <= 1:
        return single
    if feature.pattern_kind == "ANGULAR":
        step_angle = 360.0 / count
        return f"for (i=[0:{count - 1}]) rotate([0, 0, i*{step_angle}]) {single}"
    step = feature.pattern_step_mm
    if feature.pattern_kind == "LINEAR_X":
        return f"for (i=[0:{count - 1}]) translate([{step}*i, 0, 0]) {single}"
    return f"for (i=[0:{count - 1}]) translate([0, {step}*i, 0]) {single}"


def intersection_script(base_code: str, feature_block: str) -> str:
    """Пересечение базы с фичей: объём сетки = точный V_cut фичи."""
    return (
        "$fn=64;\n"
        f"intersection() {{\n  union() {{ {base_code} }}\n"
        f"  union() {{ {feature_block} }}\n}}"
    )


def difference_script(base_code: str, feature_blocks: list[str]) -> str:
    joined = "\n    ".join(feature_blocks)
    return (
        "$fn=64;\n"
        f"difference() {{\n  union() {{ {base_code} }}\n"
        f"  union() {{\n    {joined}\n  }}\n}}"
    )


def split_features(
    request: CalculateRequestDTO,
) -> tuple[
    tuple[CsgFeatureDTO, ...],
    tuple[SurfaceTagDTO, ...],
    tuple[ProfileZoneDTO, ...],
]:
    """(CSG-фичи, SURFACE_TAG-теги, PROFILE_ZONE-зоны).

    Теги и зоны геометрию не меняют; из CSG-фич declare="EXISTING"
    (уже в модели — полный цикл изготовления) в компиляциях не участвуют,
    их дельта аналитическая.
    """
    csg = tuple(f for f in request.features if isinstance(f, CsgFeatureDTO))
    tags = tuple(f for f in request.features if isinstance(f, SurfaceTagDTO))
    zones = tuple(f for f in request.features if isinstance(f, ProfileZoneDTO))
    return csg, tags, zones


async def run_pipeline(request: CalculateRequestDTO) -> ModelPipelineResult:
    """Компилирует S1 (база) → S2 (per-фича intersection) → S2' (финал).

    Raises:
        ModelPipelineError: недоступна нужная компиляция или нет модели.
        scad_compiler.ScadCompileError / ScadUnavailableError: пробрасывается
            наверх для конвертации в CalculationDataError (422/503).
    """
    csg_features, tags, zones = split_features(request)
    features: tuple[CsgFeatureDTO | SurfaceTagDTO | ProfileZoneDTO, ...] = (
        *csg_features,
        *tags,
        *zones,
    )
    if len({feature.feature_id for feature in features}) != len(features):
        raise ModelPipelineError(
            "Идентификаторы элементов feature_id должны быть уникальными."
        )
    cut_features = tuple(
        feature for feature in csg_features if feature.declare == "CUT"
    )
    requires_compiler = request.model_stl_id is None or bool(cut_features)
    if requires_compiler and not scad_compiler.is_available():
        raise ModelPipelineError(
            "OpenSCAD недоступен. Компиляция нужна для SCAD и сохранённых вырезов."
        )
    # Серверный import() из хранилища разрешён ТОЛЬКО ветке model_stl_id;
    # пользовательский scad_code проверяется санитайзером как раньше
    server_import = request.model_stl_id is not None
    if request.model_stl_id is not None:
        try:
            base_stl, base = await load_uploaded_stl(request.model_stl_id)
        except FileNotFoundError as exc:
            raise ModelPipelineError("STL не найден. Загрузите модель снова.") from exc
        except StlValidationError as exc:
            raise ModelPipelineError(str(exc)) from exc
    else:
        code = base_scad_code(request)
        compiled, base = await scad_compiler.compile_and_measure(
            code if request.uses_mesh_stock and not cut_features else f"$fn=64;\n{code}"
        )
        base_stl = compiled.stl_bytes
    if not base.valid_for_calculation:
        raise ModelPipelineError(
            "Для расчёта нужна замкнутая сетка с положительным объёмом"
        )

    base_code = base_scad_code(request) if cut_features else ""
    remaining_code = base_code
    blocks: list[str] = []
    final = base
    cuts: dict[str, FeatureCut] = {}
    for feature in csg_features:
        if feature.declare == "EXISTING":
            # Фича уже в геометрии: intersection по определению пуст —
            # вклад в съём заготовки считаем аналитически по примитиву
            cuts[feature.feature_id] = feature_pipeline.analytic_cut(
                feature.primitive, feature.pattern_count
            )
            continue
        block = feature_scad_block(feature)
        script = intersection_script(remaining_code, block)
        _, cut_mesh = await scad_compiler.compile_and_measure(
            script, allow_empty=True, allow_server_import=server_import
        )
        if cut_mesh.volume_mm3 <= 1e-8:
            cuts[feature.feature_id] = FeatureCut(v_cut_mm3=0.0, a_cut_mm2=0.0)
            continue
        blocks.append(block)
        remaining_code = difference_script(base_code, blocks)
        _, after = await scad_compiler.compile_and_measure(
            remaining_code,
            allow_server_import=server_import,
        )
        if not after.valid_for_calculation:
            raise ModelPipelineError(
                "После обработки нужна замкнутая модель с положительным объёмом"
            )
        removed = final.volume_mm3 - after.volume_mm3
        if removed < 0 or not math.isclose(
            removed, cut_mesh.volume_mm3, rel_tol=0.005, abs_tol=0.01
        ):
            raise ModelPipelineError(
                f"Не сошёлся баланс съёма для элемента {feature.feature_id}."
            )
        # У границы раздела одинаковая площадь на остатке и на вырезе.
        # Сложение площадей и вычитание старой оболочки оставляет её дважды.
        new_surface = max(
            0.0, (after.area_mm2 + cut_mesh.area_mm2 - final.area_mm2) / 2.0
        )
        cuts[feature.feature_id] = FeatureCut(v_cut_mm3=removed, a_cut_mm2=new_surface)
        final = after
    return ModelPipelineResult(base=base, final=final, cuts=cuts, base_stl=base_stl)


# --- M3: загрузка STL (сценарий Б: доработка модели заказчика) ---------------


class StlValidationError(Exception):
    """STL не прошёл проверку (размер/парсинг/нулевой объём)."""


def _measure_stl_bytes(data: bytes) -> MeshMeasurements:
    """Парсит и мерит STL-байты через trimesh (рабочий поток)."""
    import io

    import trimesh

    from app.services.scad_compiler import _enclosing_diameters, _measure_radial_section

    try:
        mesh = trimesh.load_mesh(io.BytesIO(data), file_type="stl")
    except Exception as exc:  # noqa: BLE001 — форматы ошибок trimesh разнотипны
        raise StlValidationError(f"STL не парсится: {exc}") from exc
    if isinstance(mesh, trimesh.Scene):
        mesh = mesh.dump(concatenate=True)
    if mesh is None or len(mesh.faces) == 0:
        raise StlValidationError("STL пустой или с нулевым объёмом")
    volume = abs(float(mesh.volume))
    if not math.isfinite(volume) or volume <= 0:
        raise StlValidationError("STL пустой или с нулевым объёмом")
    try:
        inertia = tuple(float(c) for c in mesh.principal_inertia_components)
    except Exception:  # noqa: BLE001
        inertia = (0.0, 0.0, 0.0)
    extents = mesh.extents
    cv, axis = _measure_radial_section(mesh)
    return MeshMeasurements(
        extents_mm=(float(extents[0]), float(extents[1]), float(extents[2])),
        volume_mm3=volume,
        area_mm2=float(mesh.area),
        principal_inertia=(inertia[0], inertia[1], inertia[2]),
        is_watertight=bool(mesh.is_watertight),
        radial_section_cv=cv,
        section_axis_xyz=axis,
        enclosing_diameters_mm=_enclosing_diameters(mesh),
    )


def measure_uploaded_stl(data: bytes) -> MeshMeasurements:
    limit = settings.scad_max_stl_mb * 1024 * 1024
    if len(data) > limit:
        raise StlValidationError(f"STL больше лимита {settings.scad_max_stl_mb} МБ")
    return _measure_stl_bytes(data)


async def save_uploaded_stl(data: bytes) -> tuple[UUID, MeshMeasurements]:
    """Валидирует и сохраняет загруженный STL, возвращает его id и метрики."""
    measurements = await asyncio.to_thread(measure_uploaded_stl, data)
    stl_id = uuid4()
    path = stl_storage_path(stl_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(path.write_bytes, data)
    return stl_id, measurements


async def load_uploaded_stl(stl_id: UUID) -> tuple[bytes, MeshMeasurements]:
    def load() -> tuple[bytes, MeshMeasurements]:
        try:
            data = stored_stl_path(stl_id).read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise StlValidationError("Не удалось прочитать сохранённый STL.") from exc
        return data, _measure_stl_bytes(data)

    return await asyncio.to_thread(load)


def delete_uploaded_stl(stl_id: UUID) -> bool:
    """Удаляет временную модель и исходные файлы STEP, если они есть."""
    path = stl_storage_path(stl_id)
    deleted = False
    for candidate in (path, path.with_suffix(".step"), path.with_suffix(".step.json")):
        try:
            candidate.unlink()
        except FileNotFoundError:
            continue
        deleted = True
    return deleted
