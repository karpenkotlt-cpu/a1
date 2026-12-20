import asyncio
import hashlib
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.domain.dto.recognition import (
    RecognitionSource,
    StepAssemblyCatalog,
    StepAssemblyChoice,
    StepAssemblyPosition,
    Vector,
)
from app.domain.engine import prismatic_route
from app.domain.engine.scad_metrics import MeshMeasurements
from app.services.model_pipeline import (
    StlValidationError,
    measure_uploaded_stl,
    stl_storage_path,
)
from app.services.step_worker import MESH_DEVIATION_MM

logger = logging.getLogger(__name__)


class StepImportError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BrepFeature(BaseModel):
    type: str
    face_id: int
    face_ids: list[int] = Field(default_factory=list)
    diameter_mm: float | None = None
    width_mm: float | None = None
    depth_mm: float | None = None
    axis: Vector | None = None
    axis_reference_mm: Vector | None = None
    axis_point_mm: Vector | None = None
    length_mm: float | None = None
    wall_length_mm: float | None = None
    entry_side_vectors: list[Vector] = Field(default_factory=list)


class BrepReport(BaseModel):
    part_family: str
    bounds_mm: tuple[Vector, Vector]
    obb_dimensions_mm: Vector | None = None
    part_volume_mm3: float
    surface_area_mm2: float
    features: list[BrepFeature]
    unresolved_face_ids: list[int]

    @property
    def extents_mm(self) -> Vector:
        low, high = self.bounds_mm
        return (high[0] - low[0], high[1] - low[1], high[2] - low[2])


class ImportedStep(BaseModel):
    source: RecognitionSource
    brep: BrepReport


PreparedStep = tuple[bytes, MeshMeasurements, ImportedStep]
SavedStep = tuple[UUID, bytes, MeshMeasurements, ImportedStep]
StepMesh = tuple[bytes, ImportedStep]


@dataclass(frozen=True)
class StepWorkerMeshes:
    primary: StepMesh
    compact: StepMesh | None = None


class WorkerResult(BaseModel):
    report: BrepReport | None = None
    source: dict[str, str | float | list[str] | StepAssemblyPosition | None] = Field(
        default_factory=dict
    )
    positions: list[StepAssemblyChoice] | None = None
    mesh_deviation_mm: float | None = None
    face_triangle_ranges: list[tuple[int, int, int]] = Field(default_factory=list)
    error_code: str | None = None
    message: str | None = None
    phase_seconds: dict[str, float] = Field(default_factory=dict)


@dataclass(frozen=True)
class StepWorkerTiming:
    compact: bool
    process_seconds: float
    phase_seconds: dict[str, float]


def is_available() -> bool:
    return settings.step_enabled and importlib.util.find_spec("OCP") is not None


_slots = asyncio.Semaphore(2)


def _worker_phase(job: Path) -> str:
    with suppress(OSError):
        return (job / "phase").read_text(encoding="ascii").strip() or "startup"
    return "startup"


def convert_step(
    data: bytes, *, occurrence_id: str | None = None
) -> tuple[bytes, ImportedStep]:
    revision = hashlib.sha256(data).hexdigest() if occurrence_id is not None else None
    result = _run_step_job(data, occurrence_id, revision)
    if isinstance(result, StepAssemblyCatalog):
        raise StepImportError(
            "assembly_selection_required", "Выберите позицию STEP-сборки."
        )
    return result.primary


def _read_worker_mesh(
    path: Path, output: WorkerResult, report: BrepReport, revision: str
) -> StepMesh:
    mesh = path.read_bytes()
    source = RecognitionSource.model_validate(
        {
            **output.source,
            "format": "step",
            "revision_sha256": revision,
            "mesh_sha256": hashlib.sha256(mesh).hexdigest(),
            "mesh_deviation_mm": output.mesh_deviation_mm,
            "face_triangle_ranges": output.face_triangle_ranges,
        }
    )
    return mesh, ImportedStep(source=source, brep=report)


def _check_job(
    data: bytes, occurrence_id: str | None, revision_sha256: str | None
) -> str:
    """Общие проверки задания; возвращает SHA-256 исходника."""
    if not is_available():
        raise StepImportError("unavailable", "Импорт STEP требует настроенного OCP.")
    if len(data) > settings.step_max_mb * 1024 * 1024:
        raise StepImportError("too_large", f"STEP больше {settings.step_max_mb} МБ.")
    if not data.lstrip().startswith(b"ISO-10303-21;"):
        raise StepImportError("unreadable_step", "Ожидается текстовый STEP Part 21.")
    revision = hashlib.sha256(data).hexdigest()
    if (occurrence_id is None) != (revision_sha256 is None):
        raise StepImportError("invalid_selection", "Укажите позицию и ревизию STEP.")
    if revision_sha256 is not None and revision_sha256 != revision:
        raise StepImportError(
            "revision_mismatch", "Файл изменился. Откройте список позиций STEP заново."
        )
    return revision


def _launch_worker(
    job: Path,
    data: bytes,
    occurrence_id: str | None,
    options: list[str],
    timeout_s: float,
    *,
    compact: bool = False,
) -> StepImportError | None:
    """Запускает процесс воркера с исходником и возвращает ошибку задания."""
    (job / "source.step").write_bytes(data)
    arguments = [
        sys.executable,
        "-m",
        "app.services.step_worker",
        str(job),
        str(settings.step_worker_memory_mb),
    ]
    if occurrence_id is not None:
        arguments.append(occurrence_id)
    arguments.extend(options)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    environment = {
        **os.environ,
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
    }
    try:
        process = subprocess.run(
            arguments,
            cwd=Path(__file__).resolve().parents[2],
            env=environment,
            timeout=timeout_s,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "STEP worker timeout: phase=%s timeout_s=%g input_bytes=%d compact=%s",
            _worker_phase(job),
            timeout_s,
            len(data),
            compact,
        )
        return StepImportError(
            "timeout", f"Превышено время обработки STEP. Лимит: {timeout_s:g} с."
        )
    except OSError as exc:
        raise StepImportError("worker_failed", "Воркер STEP недоступен.") from exc
    if process.returncode:
        logger.warning(
            "STEP worker failed: phase=%s exit_code=%s input_bytes=%d",
            _worker_phase(job),
            process.returncode,
            len(data),
        )
        return StepImportError("worker_failed", "Воркер STEP завершился с ошибкой.")
    return None


def _run_step_job(
    data: bytes,
    occurrence_id: str | None,
    revision_sha256: str | None,
    *,
    compact_brep: BrepReport | None = None,
    route_face_limit: int | None = None,
    timeout_s: float | None = None,
    timings: list[StepWorkerTiming] | None = None,
) -> StepWorkerMeshes | StepAssemblyCatalog:
    revision = _check_job(data, occurrence_id, revision_sha256)
    compact = compact_brep is not None
    options: list[str] = []
    if compact:
        options.append("--compact")
    elif route_face_limit is not None:
        options.append(f"--compact-if-over={route_face_limit}")
    timeout = settings.step_timeout_s if timeout_s is None else timeout_s
    with TemporaryDirectory(prefix="qcs-step-") as directory:
        job = Path(directory)
        result_path = job / "result.json"
        started = monotonic()
        worker_error = _launch_worker(
            job, data, occurrence_id, options, timeout, compact=compact
        )
        process_seconds = monotonic() - started
        if (
            worker_error is not None
            and worker_error.code == "timeout"
            and not compact
            and timeout_s is None
            and not result_path.is_file()
            and _worker_phase(job) == "tessellation"
        ):
            # The first attempt ran out of time while tessellating: helical
            # faces of a fine multi-turn thread take Delabella minutes. Retry
            # once in --loose mode (the Watson mesher, 0.01 mm deflection);
            # the mesh still passes the B-Rep cross-check, and the doubled
            # budget bounds the total wait.
            logger.info(
                "STEP worker exceeded the budget at tessellation, retrying loose"
            )
            started = monotonic()
            worker_error = _launch_worker(
                job, data, occurrence_id, ["--loose"], 2 * settings.step_timeout_s
            )
            process_seconds = monotonic() - started
        # A compact attempt can fail after the primary mesh has been published.
        if worker_error is not None and (
            route_face_limit is None or not result_path.is_file()
        ):
            raise worker_error
        try:
            output = WorkerResult.model_validate_json(result_path.read_bytes())
            if timings is not None:
                timings.append(
                    StepWorkerTiming(compact, process_seconds, output.phase_seconds)
                )
            if output.error_code:
                raise StepImportError(
                    output.error_code, output.message or "Проверьте STEP."
                )
            if output.positions is not None and occurrence_id is None:
                return StepAssemblyCatalog(
                    positions=output.positions, revision_sha256=revision
                )
            report = compact_brep if compact else output.report
            if report is None:
                raise ValueError("Missing worker report")
            primary = _read_worker_mesh(job / "model.stl", output, report, revision)
        except (OSError, ValueError) as exc:
            if worker_error is not None:
                raise worker_error from exc
            raise StepImportError(
                "worker_failed", "Не удалось получить геометрию STEP."
            ) from exc
        candidate = None
        compact_path = job / "compact.json"
        if (
            worker_error is None
            and route_face_limit is not None
            and compact_path.is_file()
        ):
            try:
                compact_output = WorkerResult.model_validate_json(
                    compact_path.read_bytes()
                )
                output.phase_seconds.update(compact_output.phase_seconds)
                ranges = compact_output.face_triangle_ranges
                if ranges and ranges[-1][2] <= route_face_limit:
                    candidate = _read_worker_mesh(
                        job / "compact.stl", compact_output, report, revision
                    )
            except (OSError, ValueError) as exc:
                logger.info("STEP compact tessellation unavailable: %s", exc)
        return StepWorkerMeshes(primary, candidate)


def _validated_mesh(
    data: bytes, report: BrepReport, mesh_deviation_mm: float | None
) -> MeshMeasurements:
    mesh = measure_uploaded_stl(data)
    if not mesh.valid_for_calculation:
        raise StepImportError(
            "mesh_not_closed", "Тесселяция STEP не замкнута. Проверьте деталь."
        )
    exact_extents = [high - low for low, high in zip(*report.bounds_mm, strict=True)]
    # An inscribed mesh undershoots a curved extent by up to one deflection
    # per side, so the budget is two deflections plus a margin for the
    # mesher overshooting its own target.
    extent_tolerance = 2 * (mesh_deviation_mm or MESH_DEVIATION_MM) + 0.001
    extent_diffs = [
        actual - exact
        for actual, exact in zip(mesh.extents_mm, exact_extents, strict=True)
    ]
    volume_error = abs(mesh.volume_mm3 - report.part_volume_mm3) / (
        report.part_volume_mm3
    )
    problems: list[str] = []
    if any(abs(diff) > extent_tolerance for diff in extent_diffs):
        axis, diff = max(enumerate(extent_diffs), key=lambda item: abs(item[1]))
        problems.append(
            f"габарит по оси {axis + 1} — {abs(diff):.4f} мм "
            f"при допуске {extent_tolerance:.4f} мм"
        )
    if volume_error > 0.005:
        problems.append(f"объём — {100 * volume_error:.2f}% при допуске 0.50%")
    if problems:
        raise StepImportError(
            "mesh_deviation",
            "Тесселяция STEP расходится с измерениями B-Rep: "
            + "; ".join(problems)
            + ".",
        )
    return mesh


def _compact_mesh(
    data: bytes,
    metadata: ImportedStep,
    timeout_s: float,
) -> PreparedStep | None:
    position = metadata.source.assembly_position
    result = _run_step_job(
        data,
        position.occurrence_id if position else None,
        metadata.source.revision_sha256 if position else None,
        compact_brep=metadata.brep,
        timeout_s=timeout_s,
    )
    if isinstance(result, StepAssemblyCatalog):
        return None
    return _validate_compact_mesh(result.primary, metadata)


def _validate_compact_mesh(
    candidate: StepMesh, metadata: ImportedStep
) -> PreparedStep | None:
    data_stl, compact = candidate
    old_ranges = metadata.source.face_triangle_ranges
    ranges = compact.source.face_triangle_ranges
    if (
        compact.source.revision_sha256 != metadata.source.revision_sha256
        or compact.source.assembly_position != metadata.source.assembly_position
        or not ranges
        or ranges[-1][2] > prismatic_route.MAX_FACES
        or [face for face, _, _ in ranges] != [face for face, _, _ in old_ranges]
    ):
        return None
    mesh = _validated_mesh(data_stl, metadata.brep, metadata.source.mesh_deviation_mm)
    source = compact.source.model_copy(
        update={"initial_triangle_count": old_ranges[-1][2]}
    )
    return data_stl, mesh, ImportedStep(source=source, brep=metadata.brep)


def prepare_step_upload(
    data: bytes,
    occurrence_id: str | None,
    revision_sha256: str | None,
    *,
    timings: list[StepWorkerTiming] | None = None,
) -> PreparedStep | StepAssemblyCatalog:
    result = _run_step_job(
        data,
        occurrence_id,
        revision_sha256,
        route_face_limit=prismatic_route.MAX_FACES,
        timings=timings,
    )
    if isinstance(result, StepAssemblyCatalog):
        return result
    mesh_bytes, metadata = result.primary
    mesh = _validated_mesh(mesh_bytes, metadata.brep, metadata.source.mesh_deviation_mm)
    if result.compact is not None:
        try:
            if candidate := _validate_compact_mesh(result.compact, metadata):
                return candidate
        except (StepImportError, StlValidationError, OSError) as exc:
            logger.info("STEP compact tessellation unavailable: %s", exc)
    return mesh_bytes, mesh, metadata


async def upload_step(
    data: bytes,
    occurrence_id: str | None = None,
    revision_sha256: str | None = None,
) -> SavedStep | StepAssemblyCatalog:
    return await _process_upload(
        data, partial(prepare_step_upload, data, occurrence_id, revision_sha256)
    )


async def _process_upload(
    data: bytes, prepare: Callable[[], PreparedStep | StepAssemblyCatalog]
) -> SavedStep | StepAssemblyCatalog:
    async with _slots:
        worker = asyncio.create_task(asyncio.to_thread(prepare))
        try:
            result = await asyncio.shield(worker)
        except asyncio.CancelledError:
            with suppress(StepImportError, StlValidationError, OSError):
                await worker
            raise
        if isinstance(result, StepAssemblyCatalog):
            return result
        mesh_bytes, mesh, metadata = result
        stl_id = await asyncio.to_thread(_save_step, data, mesh_bytes, metadata)
    return stl_id, mesh_bytes, mesh, metadata


def _read_step_file(stl_id: UUID, metadata: ImportedStep) -> bytes:
    path = stl_storage_path(stl_id).with_suffix(".step")
    limit = settings.step_max_mb * 1024 * 1024
    try:
        with path.open("rb") as source:
            data = source.read(limit + 1)
    except FileNotFoundError as exc:
        raise StepImportError(
            "step_not_found", "Исходный STEP для этой модели недоступен."
        ) from exc
    except OSError as exc:
        raise StepImportError("storage_failed", "Не удалось открыть STEP.") from exc
    if len(data) > limit:
        raise StepImportError("too_large", "Исходный STEP превышает лимит размера.")
    if hashlib.sha256(data).hexdigest() != metadata.source.revision_sha256:
        raise StepImportError(
            "revision_mismatch", "Сохранённая ревизия STEP изменилась."
        )
    return data


def read_step_source(stl_id: UUID) -> tuple[bytes, ImportedStep]:
    """Исходник и снимок любой сохранённой модели STEP."""
    metadata = load_metadata(stl_id)
    if metadata is None or metadata.source.format != "step":
        raise StepImportError(
            "step_not_found", "Исходный STEP для этой модели недоступен."
        )
    return _read_step_file(stl_id, metadata), metadata


def _read_original_step(stl_id: UUID) -> tuple[bytes, ImportedStep]:
    metadata = load_metadata(stl_id)
    if metadata is None or metadata.source.format != "step":
        raise StepImportError(
            "step_not_found", "Исходный STEP для этой модели недоступен."
        )
    ranges = metadata.source.face_triangle_ranges
    if (
        not ranges
        or ranges[-1][2] <= prismatic_route.MAX_FACES
        or metadata.brep.part_family == "turning_candidate"
    ):
        raise StepImportError(
            "route_mesh_not_needed",
            "Модель уже подходит для своего расчётного маршрута.",
        )
    return _read_step_file(stl_id, metadata), metadata


def _export_step_source(
    data: bytes, occurrence_id: str | None, revision_sha256: str | None
) -> bytes:
    _check_job(data, occurrence_id, revision_sha256)
    with TemporaryDirectory(prefix="qcs-step-editor-") as directory:
        job = Path(directory)
        if error := _launch_worker(
            job, data, occurrence_id, ["--export-step"], settings.step_timeout_s
        ):
            raise error
        try:
            output = WorkerResult.model_validate_json(
                (job / "result.json").read_bytes()
            )
            if output.error_code:
                raise StepImportError(
                    output.error_code, output.message or "Проверьте STEP."
                )
            return (job / "local.step").read_bytes()
        except (OSError, ValueError) as exc:
            raise StepImportError(
                "worker_failed", "Не удалось подготовить STEP для редактора."
            ) from exc


async def export_editor_step(stl_id: UUID) -> tuple[bytes, ImportedStep]:
    """STEP выбранного тела в системе координат расчёта — исходник для редактора.

    Воркер записывает одно тело в миллиметрах: исходник сборки содержит все
    позиции, а расчёт выполняется по выбранной без размещения в сборке.
    """
    data, metadata = await asyncio.to_thread(read_step_source, stl_id)
    position = metadata.source.assembly_position
    async with _slots:
        source = await asyncio.to_thread(
            _export_step_source,
            data,
            position.occurrence_id if position else None,
            metadata.source.revision_sha256 if position else None,
        )
    return source, metadata


async def prepare_saved_step(stl_id: UUID) -> SavedStep:
    data, metadata = await asyncio.to_thread(_read_original_step, stl_id)

    def prepare() -> PreparedStep:
        if result := _compact_mesh(data, metadata, 2 * settings.step_timeout_s):
            return result
        raise StepImportError(
            "route_mesh_limit",
            "Не удалось получить расчётную сетку в пределах лимита маршрута.",
        )

    result = await _process_upload(data, prepare)
    assert not isinstance(result, StepAssemblyCatalog)
    return result


def _save_step(data: bytes, mesh_bytes: bytes, metadata: ImportedStep) -> UUID:
    stl_id = uuid4()
    path = stl_storage_path(stl_id)
    original = path.with_suffix(".step")
    saved_metadata = path.with_suffix(".step.json")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(data)
        saved_metadata.write_text(metadata.model_dump_json(), encoding="utf-8")
        path.write_bytes(mesh_bytes)
    except OSError as exc:
        for item in (path, saved_metadata, original):
            with suppress(OSError):
                item.unlink(missing_ok=True)
        raise StepImportError("storage_failed", "Не удалось сохранить STEP.") from exc
    return stl_id


def copy_step_source(source_id: UUID, target_id: UUID) -> ImportedStep | None:
    """Переносит исходник и снимок STEP на версию, переданную без CAD-правок.

    None означает, что исходная модель не STEP или её сетка изменилась:
    тогда новая версия остаётся обычной STL.
    """
    metadata = load_metadata(source_id)
    if metadata is None or metadata.source.format != "step":
        return None
    target = stl_storage_path(target_id)
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise StepImportError(
            "storage_failed", "Не удалось прочитать сетку модели."
        ) from exc
    if hashlib.sha256(data).hexdigest() != metadata.source.mesh_sha256:
        return None
    try:
        target.with_suffix(".step.json").write_text(
            metadata.model_dump_json(), encoding="utf-8"
        )
        shutil.copyfile(
            stl_storage_path(source_id).with_suffix(".step"),
            target.with_suffix(".step"),
        )
    except OSError as exc:
        raise StepImportError("storage_failed", "Не удалось сохранить STEP.") from exc
    return metadata


def load_metadata(stl_id: UUID, mesh_sha256: str | None = None) -> ImportedStep | None:
    path = stl_storage_path(stl_id).with_suffix(".step.json")
    try:
        result = ImportedStep.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError) as exc:
        raise StepImportError(
            "storage_failed", "Снимок распознавания STEP недоступен."
        ) from exc
    if mesh_sha256 is not None and mesh_sha256 != result.source.mesh_sha256:
        raise StepImportError(
            "storage_failed", "Сетка STEP расходится с сохранённой ревизией."
        )
    return result
