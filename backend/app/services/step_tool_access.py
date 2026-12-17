import asyncio
import json
import logging
import math
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from app.core.config import settings
from app.domain.dto.recognition import PartRecognitionResult, RecognitionSource
from app.domain.dto.tool_access import (
    AccessMeshReference,
    StepToolAccessPlan,
    ToolAccessReport,
)
from app.services.model_pipeline import ModelPipelineError, stored_stl_path

logger = logging.getLogger(__name__)
_slots = asyncio.Semaphore(2)


def matches_step_source(plan: StepToolAccessPlan, source: RecognitionSource) -> bool:
    position = source.assembly_position
    return (
        source.format == "step"
        and source.revision_sha256 == plan.step_sha256
        and source.mesh_sha256 == plan.mesh_sha256
        and (position.occurrence_id if position else None) == plan.occurrence_id
    )


def _check_binding(
    plan: StepToolAccessPlan, recognition: PartRecognitionResult | None
) -> str | None:
    if recognition is None:
        return "Проверка доступа требует распознанного маршрута STEP."
    if not matches_step_source(plan, recognition.source):
        return "Проверка доступа относится к другой ревизии или позиции STEP."
    stock = recognition.stock
    if (
        stock is None
        or stock.type != "plate"
        or not all(
            math.isclose(stock.profile_dimensions_mm.get(axis, 0), size, abs_tol=1e-6)
            for axis, size in zip(
                ("length", "width", "height"), plan.plate_dimensions_mm, strict=True
            )
        )
    ):
        return "Заготовка в проверке доступа отличается от рассчитанной плиты."
    operations = {
        (setup.setup_id, operation.op_id): operation
        for setup in recognition.setups
        for operation in setup.operations
    }
    for case in plan.cases:
        operation = operations.get((case.setup_id, case.operation_id))
        if (
            operation is None
            or operation.type != case.operation_type
            or set(operation.target_feature_ids) != set(case.target_feature_ids)
        ):
            return f"Изменился переход {case.setup_id} / {case.operation_id}."
    return None


def _file_reference(mesh: AccessMeshReference) -> dict[str, str]:
    return {
        "stl": str(stored_stl_path(mesh.stl_id)),
        "revision_sha256": mesh.revision_sha256,
    }


def _run_worker(
    plan: StepToolAccessPlan, recognition: PartRecognitionResult
) -> ToolAccessReport:
    try:
        finished_part = _file_reference(
            AccessMeshReference(
                stl_id=recognition.part_id, revision_sha256=plan.mesh_sha256
            )
        )
        cases = [
            {
                **case.model_dump(
                    mode="json",
                    exclude={"operation_type", "target_feature_ids"},
                ),
                "finished_part": finished_part,
                "workpiece": _file_reference(case.workpiece),
                "fixtures": {
                    key: _file_reference(mesh) for key, mesh in case.fixtures.items()
                },
                "allowed_removal": _file_reference(case.allowed_removal)
                if case.allowed_removal
                else None,
            }
            for case in plan.cases
        ]
        with TemporaryDirectory(prefix="qcs-access-") as directory:
            job = Path(directory)
            manifest = job / "access.json"
            output = job / "report.json"
            manifest.write_text(json.dumps({"cases": cases}), encoding="utf-8")
            process = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "app.services.tool_access_worker",
                    str(manifest),
                    "--output",
                    str(output),
                    "--memory-mb",
                    str(settings.step_worker_memory_mb),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env={
                    **os.environ,
                    "APP_SCAD_MAX_STL_MB": str(settings.scad_max_stl_mb),
                    "OPENBLAS_NUM_THREADS": "1",
                    "OMP_NUM_THREADS": "1",
                },
                timeout=settings.step_timeout_s,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                check=False,
            )
            if process.returncode not in (0, 1):
                raise ValueError(f"Access worker exited with {process.returncode}")
            report = ToolAccessReport.model_validate_json(output.read_bytes())
        expected = [
            (case.name, case.setup_id, case.operation_id) for case in plan.cases
        ]
        measured = [
            (case.name, case.setup_id, case.operation_id) for case in report.cases
        ]
        if measured != expected:
            raise ValueError("Access worker returned an incomplete report")
        if (process.returncode == 0) != (report.status == "clear"):
            raise ValueError("Access worker returned an inconsistent status")
        return report
    except subprocess.TimeoutExpired:
        logger.warning("STEP tool access exceeded %.3f s", settings.step_timeout_s)
        return ToolAccessReport(
            status="incomplete", detail="Превышено время проверки доступа инструмента."
        )
    except (OSError, ValueError, ModelPipelineError):
        logger.exception("Could not check STEP tool access")
        return ToolAccessReport(
            status="incomplete",
            detail="Не удалось выполнить проверку доступа инструмента.",
        )


async def check_step_tool_access(
    plan: StepToolAccessPlan, recognition: PartRecognitionResult | None
) -> ToolAccessReport:
    if issue := _check_binding(plan, recognition):
        return ToolAccessReport(status="incomplete", detail=issue)
    assert recognition is not None
    async with _slots:
        worker = asyncio.create_task(asyncio.to_thread(_run_worker, plan, recognition))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise


def tool_access_review_reasons(report: ToolAccessReport) -> list[str]:
    if report.detail:
        return [report.detail]
    return [
        f"{case.setup_id} / {case.operation_id} ({case.name}): "
        + (
            "обнаружена коллизия инструмента или оснастки."
            if case.status == "blocked"
            else (case.detail or "проверка доступа инструмента не завершена.")
        )
        for case in report.cases
        if case.status != "clear"
    ]


def tool_access_assets(plan: StepToolAccessPlan) -> dict[UUID, str]:
    assets = {}
    for case in plan.cases:
        meshes = [case.workpiece, *case.fixtures.values()]
        if case.allowed_removal is not None:
            meshes.append(case.allowed_removal)
        assets.update({mesh.stl_id: mesh.revision_sha256 for mesh in meshes})
    return assets
