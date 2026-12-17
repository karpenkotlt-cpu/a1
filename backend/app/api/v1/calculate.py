from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.api.deps import get_uow, require_roles
from app.db.models import User
from app.domain.dto.calculation import (
    BatchPriceDTO,
    CalculateRequestDTO,
    CalculationResultDTO,
    SandboxRequestDTO,
)
from app.domain.dto.step_residual import ResidualEvidence, Sha256, StepResidualApproval
from app.domain.dto.tool_access import StepToolAccessPlan
from app.domain.enums import UserRole
from app.domain.setup_reference import (
    SetupReference,
    source_mismatch,
    validate_manual_faces,
)
from app.repositories.uow import UnitOfWork
from app.services import step_import
from app.services.billing import check_calculation_mode
from app.services.calculation_service import (
    CalculationDataError,
    CalculationRevisionChanged,
    CalculationService,
)
from app.services.step_residual_approval import confirm_residual
from app.services.step_tool_access import matches_step_source

router = APIRouter(prefix="/calculate", tags=["calculate"])


class StepResidualApprovalRequest(BaseModel):
    request: CalculateRequestDTO
    expected_calculation_version: Sha256
    evidence: ResidualEvidence


@router.post("/step-residual-approval")
async def approve_step_residual(
    payload: StepResidualApprovalRequest,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.TECHNOLOGIST))],
) -> StepResidualApproval:
    check_calculation_mode(user, payload.request.calculation_mode)
    try:
        result = await CalculationService(uow).calculate(payload.request)
    except CalculationRevisionChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CalculationDataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if result.calculation_version != payload.expected_calculation_version:
        raise HTTPException(
            status_code=409, detail="Расчёт обновился. Проверьте остаток ещё раз."
        )
    review = result.report.step_residual_review if result.report else None
    if review is None or review.decision is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                "Подтверждение доступно для остатка свыше 0,5% и до 2% включительно."
            ),
        )
    return confirm_residual(
        review.fingerprint, payload.evidence, user.id, user.full_name or f"№{user.id}"
    )


@router.post("/setup-reference/{model_id}")
def validate_setup_reference(
    model_id: UUID,
    reference: SetupReference,
    _user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> SetupReference:
    try:
        step = step_import.load_metadata(model_id)
    except step_import.StepImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if step is None:
        raise HTTPException(status_code=404, detail="Для сверки загрузите STEP.")
    if mismatch := source_mismatch(reference, step.source):
        messages = {
            "revision_mismatch": "Карта относится к другой ревизии STEP.",
            "occurrence_mismatch": "Карта относится к другой позиции STEP-сборки.",
        }
        raise HTTPException(status_code=409, detail=messages[mismatch])
    try:
        validate_manual_faces(reference, step.source)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return reference


@router.post("/step-tool-access/{model_id}")
def validate_tool_access_plan(
    model_id: UUID,
    plan: StepToolAccessPlan,
    _user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> StepToolAccessPlan:
    try:
        step = step_import.load_metadata(model_id)
    except step_import.StepImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if step is None:
        raise HTTPException(status_code=404, detail="Для проверки загрузите STEP.")
    if not matches_step_source(plan, step.source):
        raise HTTPException(
            status_code=409, detail="Проверка доступа относится к другой ревизии STEP."
        )
    return plan


@router.post("/25d-feature")
async def calculate_25d_feature(
    payload: CalculateRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> CalculationResultDTO:
    check_calculation_mode(user, payload.calculation_mode)
    try:
        return await CalculationService(uow).calculate(payload)
    except CalculationRevisionChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except CalculationDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("/25d-feature/ladder")
async def calculate_batch_ladder(
    payload: CalculateRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> list[BatchPriceDTO]:
    """Цены за деталь по тиражам 1/5/10/25/50/100 + текущая партия."""
    check_calculation_mode(user, payload.calculation_mode)
    try:
        return await CalculationService(uow).ladder(payload)
    except CalculationRevisionChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except CalculationDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("/25d-feature/sandbox")
async def calculate_sandbox(
    payload: SandboxRequestDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> CalculationResultDTO:
    """P4 «Песочница норматива»: эталонная деталь с подменой одного
    норматива НСИ — влияние до сохранения (БД и кеш не затрагиваются)."""
    check_calculation_mode(user, payload.request.calculation_mode)
    try:
        return await CalculationService(uow).sandbox(payload.request, payload.override)
    except CalculationRevisionChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except CalculationDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
