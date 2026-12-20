import asyncio
import base64
import hashlib
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from app.api.deps import get_uow, require_roles
from app.core.config import settings
from app.db.models import User
from app.domain.dto.recognition import PartRecognitionResult, StepAssemblyCatalog
from app.domain.dto.route import RouteDeclarations
from app.domain.engine.feature_pipeline import MORPHOLOGY_TURNING, detect_morphology
from app.domain.engine.prismatic_route import Axis
from app.domain.engine.scad_metrics import MeshMeasurements
from app.domain.engine.volume_guard import CutMesh
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services import model_pipeline, scad_compiler, solidcraft, step_import
from app.services.mesh_route import (
    SuggestedRouteDTO,
    attach_equipment_warnings,
    gear_pressure_angle_default,
    route_cut_mesh,
)
from app.services.mesh_route import suggest_route as _suggest_route
from app.services.part_recognition import recognize_part

router = APIRouter(prefix="/scad", tags=["scad"])


class ScadPreviewRequest(BaseModel):
    scad_code: str = Field(min_length=1, max_length=100_000)
    route_declarations: RouteDeclarations | None = None


class ScadPreviewResponse(BaseModel):
    """Лёгкое превью: STL для вьюпорта + метрики; расчёт — отдельно."""

    stl_base64: str
    mesh_sha256: str
    bbox_mm: list[float]
    v_net_cm3: float
    valid_for_calculation: bool
    compile_ms: int
    suggested_route: SuggestedRouteDTO | None = None
    detected_morphology: str
    recognition: PartRecognitionResult | None = None


@router.post("/preview")
async def preview_scad(
    payload: ScadPreviewRequest,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> ScadPreviewResponse:
    try:
        compiled, mesh = await scad_compiler.compile_and_measure(payload.scad_code)
    except scad_compiler.ScadUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except scad_compiler.ScadCompileError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    route = await asyncio.to_thread(
        _suggest_route,
        compiled.stl_bytes,
        mesh,
        payload.scad_code,
        payload.route_declarations,
        default_pressure_angle_deg=await gear_pressure_angle_default(uow),
    )
    route = await attach_equipment_warnings(route, uow)
    source_id = uuid5(NAMESPACE_URL, f"qcs:scad:{payload.scad_code}")
    return ScadPreviewResponse(
        stl_base64=base64.b64encode(compiled.stl_bytes).decode("ascii"),
        mesh_sha256=hashlib.sha256(compiled.stl_bytes).hexdigest(),
        bbox_mm=[round(axis, 3) for axis in mesh.extents_mm],
        v_net_cm3=round(mesh.volume_mm3 / 1000.0, 3),
        valid_for_calculation=mesh.valid_for_calculation,
        compile_ms=compiled.compile_ms,
        suggested_route=route,
        recognition=recognize_part(
            source_id, compiled.stl_bytes, mesh, route, scad_code=payload.scad_code
        ),
        detected_morphology=(
            MORPHOLOGY_TURNING
            if route and route.gear
            else detect_morphology(mesh.principal_inertia, mesh.radial_section_cv)
        ),
    )


@router.get("/capability")
async def scad_capability() -> dict[str, bool]:
    """Kill-switch + наличие бинарника: фронт прячет SCAD-режимы, если false."""
    return {
        "scad_available": scad_compiler.is_available(),
        "step_available": step_import.is_available(),
    }


class UploadedStlResponse(BaseModel):
    """Загруженная базовая модель (сценарий Б): id + снимок метрик."""

    stl_id: UUID
    mesh_sha256: str
    bbox_mm: list[float]
    v_net_cm3: float
    is_watertight: bool
    valid_for_calculation: bool
    detected_morphology: str
    suggested_route: SuggestedRouteDTO | None = None
    cad_revision_id: UUID | None = None
    route_declarations: RouteDeclarations | None = None
    source_unchanged: bool = False
    recognition: PartRecognitionResult | None = None


class RestoredStlResponse(UploadedStlResponse):
    stl_base64: str


async def stl_metadata(
    stl_id: UUID,
    data: bytes,
    mesh: MeshMeasurements,
    uow: UnitOfWork,
    declarations: RouteDeclarations | None = None,
    *,
    cad_revision_id: UUID | None = None,
    source_unchanged: bool = False,
    prismatic_hints: tuple[Axis, ...] = (),
    step: step_import.ImportedStep | None = None,
) -> UploadedStlResponse:
    threads = await asyncio.to_thread(solidcraft.stored_threads, stl_id)
    route = await asyncio.to_thread(
        _suggest_route,
        data,
        mesh,
        None,
        declarations,
        prismatic_hints=prismatic_hints,
        step_source=step.source if step is not None else None,
        threads=threads,
        default_pressure_angle_deg=await gear_pressure_angle_default(uow),
    )
    route = await attach_equipment_warnings(route, uow)
    return UploadedStlResponse(
        stl_id=stl_id,
        mesh_sha256=hashlib.sha256(data).hexdigest(),
        bbox_mm=[round(axis, 3) for axis in mesh.extents_mm],
        v_net_cm3=round(mesh.volume_mm3 / 1000.0, 3),
        is_watertight=mesh.is_watertight,
        valid_for_calculation=mesh.valid_for_calculation,
        detected_morphology=(
            MORPHOLOGY_TURNING
            if route and route.gear
            else detect_morphology(mesh.principal_inertia, mesh.radial_section_cv)
        ),
        suggested_route=route,
        recognition=recognize_part(stl_id, data, mesh, route, step=step),
        cad_revision_id=cad_revision_id,
        route_declarations=declarations,
        source_unchanged=source_unchanged,
    )


async def _load_stl(stl_id: UUID) -> tuple[bytes, MeshMeasurements]:
    try:
        return await model_pipeline.load_uploaded_stl(stl_id)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="STL не найден"
        ) from exc
    except model_pipeline.StlValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("/upload", response_model=UploadedStlResponse)
async def upload_stl(
    file: Annotated[UploadFile, File(description="Бинарный/ASCII STL")],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> UploadedStlResponse:
    """Сохраняет STL заказчика в серверное хранилище (M3).

    Файл валидируется trimesh (объём > 0), морфология снимается сразу —
    далее stl_id используется в MODEL-режиме расчёта (model_stl_id);
    серверный     import() подставляется конвейером, пользовательский код с
    import() по-прежнему отвергается санитайзером.
    """
    data = await file.read()
    try:
        stl_id, mesh = await model_pipeline.save_uploaded_stl(data)
    except model_pipeline.StlValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return await stl_metadata(stl_id, data, mesh, uow)


@router.post("/upload/{stl_id}/restore")
async def restore_uploaded_stl(
    stl_id: UUID,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    declarations: RouteDeclarations | None = None,
) -> RestoredStlResponse:
    data, mesh = await _load_stl(stl_id)
    try:
        step = await asyncio.to_thread(
            step_import.load_metadata, stl_id, hashlib.sha256(data).hexdigest()
        )
    except step_import.StepImportError as exc:
        raise _step_http_error(exc) from exc
    revision, declarations = await asyncio.to_thread(
        solidcraft.load_stl_revision, stl_id, data, mesh, declarations
    )
    metadata = await stl_metadata(
        stl_id,
        data,
        mesh,
        uow,
        declarations,
        cad_revision_id=revision.id if revision is not None else None,
        source_unchanged=revision.source_unchanged if revision is not None else False,
        prismatic_hints=solidcraft.prismatic_axes(revision),
        step=step,
    )
    return RestoredStlResponse(
        **metadata.model_dump(), stl_base64=base64.b64encode(data).decode("ascii")
    )


def _step_http_error(exc: step_import.StepImportError) -> HTTPException:
    code = {
        "unavailable": 503,
        "worker_failed": 503,
        "timeout": 504,
        "too_large": 413,
        "storage_failed": 500,
        "step_not_found": 404,
        "revision_mismatch": 409,
    }.get(exc.code, 422)
    return HTTPException(
        status_code=code,
        detail=str(exc),
        headers={
            "X-Recognition-Status": "review_required" if code == 422 else "failed",
            "X-Recognition-Reason": exc.code,
        },
    )


@router.post("/upload-step")
async def upload_step(
    file: Annotated[UploadFile, File(description="STEP Part 21")],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    occurrence_id: Annotated[
        str | None, Form(max_length=128, pattern=r"^[1-9][0-9]*(\.[1-9][0-9]*)*$")
    ] = None,
    revision_sha256: Annotated[str | None, Form(pattern=r"^[a-f0-9]{64}$")] = None,
) -> RestoredStlResponse | StepAssemblyCatalog:
    limit = settings.step_max_mb * 1024 * 1024
    data = await file.read(limit + 1)
    try:
        result = await step_import.upload_step(data, occurrence_id, revision_sha256)
    except step_import.StepImportError as exc:
        raise _step_http_error(exc) from exc
    except model_pipeline.StlValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(result, StepAssemblyCatalog):
        return result
    stl_id, mesh_bytes, mesh, step = result
    response = await stl_metadata(stl_id, mesh_bytes, mesh, uow, step=step)
    return RestoredStlResponse(
        **response.model_dump(), stl_base64=base64.b64encode(mesh_bytes).decode("ascii")
    )


@router.post("/upload/{stl_id}/prepare-step-route")
async def prepare_saved_step_route(
    stl_id: UUID,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> RestoredStlResponse:
    try:
        prepared_id, data, mesh, step = await step_import.prepare_saved_step(stl_id)
    except step_import.StepImportError as exc:
        raise _step_http_error(exc) from exc
    except model_pipeline.StlValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    metadata = await stl_metadata(prepared_id, data, mesh, uow, step=step)
    return RestoredStlResponse(
        **metadata.model_dump(), stl_base64=base64.b64encode(data).decode("ascii")
    )


@router.post("/upload/{stl_id}/route")
async def analyze_uploaded_route(
    stl_id: UUID,
    declarations: RouteDeclarations,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> SuggestedRouteDTO | None:
    """Повторный анализ загруженной STL с уточнениями технолога."""
    data, mesh = await _load_stl(stl_id)
    revision, effective = await asyncio.to_thread(
        solidcraft.load_stl_revision, stl_id, data, mesh, declarations
    )
    route = await asyncio.to_thread(
        _suggest_route,
        data,
        mesh,
        None,
        effective,
        prismatic_hints=solidcraft.prismatic_axes(revision),
        threads=solidcraft.cad_threads(revision),
        default_pressure_angle_deg=await gear_pressure_angle_default(uow),
    )
    return await attach_equipment_warnings(route, uow)


@router.get("/route-cut/{ref}/{step_order}")
async def read_cut_mesh(
    ref: str,
    step_order: int,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> CutMesh:
    try:
        mesh = await asyncio.to_thread(route_cut_mesh, ref, step_order)
    except KeyError as exc:
        raise HTTPException(
            404, "План обновился. Пересчитайте смету или откройте модель заново."
        ) from exc
    if mesh is None:
        raise HTTPException(404, "Объёмная зона съёма недоступна для этого перехода.")
    return mesh


@router.delete("/upload/{stl_id}")
async def delete_stl(
    stl_id: UUID,
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> dict[str, bool]:
    if await uow.quotes.references_stl(stl_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="STL используется сохранённым расчётом.",
        )
    deleted = await asyncio.to_thread(model_pipeline.delete_uploaded_stl, stl_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="STL не найден"
        )
    return {"deleted": True}
