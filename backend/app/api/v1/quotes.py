from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import AwareDatetime

from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.quote import (
    AnalogueQueryDTO,
    AnalogueRowDTO,
    QuoteCreateDTO,
    QuoteDecisionDTO,
    QuoteDecisionInputDTO,
    QuoteDetailDTO,
    QuoteFeedbackCreateDTO,
    QuoteFeedbackReadDTO,
    QuoteReadDTO,
    QuoteRecalculationDTO,
    QuoteReplayDTO,
)
from app.domain.dto.resource_calendar import (
    QuoteCalendarBookingDTO,
    QuoteCalendarConfirmDTO,
    QuoteCalendarPlanDTO,
)
from app.domain.engine.quote_decision import evaluate_quote
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.billing import require_production_access
from app.services.calculation_service import (
    CalculationDataError,
    CalculationRevisionChanged,
)
from app.services.drawing_service import DrawingNotFound, DrawingRequirementsChanged
from app.services.quote_calendar_service import (
    QuoteCalendarService,
    QuoteCalendarUnavailable,
)
from app.services.quote_export import build_quote_xlsx
from app.services.quote_service import (
    QuoteCalculationChanged,
    QuoteFeedbackConflict,
    QuoteFeedbackSectionUnavailable,
    QuoteHasBooking,
    QuotePermissionError,
    QuoteService,
)
from app.services.resource_calendar_service import CalendarConflict, CalendarNotFound

router = APIRouter(prefix="/quotes", tags=["quotes"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CalendarEditor = Annotated[
    User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
]


@contextmanager
def _quote_calendar_errors() -> Iterator[None]:
    try:
        yield
    except CalendarNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except CalendarConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except QuoteCalendarUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_quote(
    payload: QuoteCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> QuoteDetailDTO:
    try:
        return await QuoteService(uow).create(user, payload)
    except (
        CalculationRevisionChanged,
        QuoteCalculationChanged,
        DrawingRequirementsChanged,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except DrawingNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except CalculationDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.get("")
async def list_quotes(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[QuoteReadDTO]:
    return list(await QuoteService(uow).list_all())


@router.post("/similar")
async def find_similar_quotes(
    payload: AnalogueQueryDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[AnalogueRowDTO]:
    """Метод аналогов: похожие сохранённые КП по шаблону/габариту/ISO."""
    try:
        return list(await QuoteService(uow).find_analogues(payload))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.get("/{quote_id}")
async def get_quote(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> QuoteDetailDTO:
    quote = await QuoteService(uow).get(quote_id)
    if quote is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    return quote


@router.get("/{quote_id}/replay")
async def replay_quote(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> QuoteReplayDTO:
    replay = await QuoteService(uow).replay(quote_id)
    if replay is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    return replay


@router.post("/{quote_id}/recalculate")
async def recalculate_quote(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[
        User,
        Depends(require_roles(UserRole.MANAGER, UserRole.TECHNOLOGIST, UserRole.ADMIN)),
    ],
) -> QuoteRecalculationDTO:
    try:
        calculation = await QuoteService(uow).recalculate(quote_id, user)
    except CalculationRevisionChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except CalculationDataError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    if calculation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    return calculation


@router.get("/{quote_id}/feedback")
async def list_quote_feedback(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[QuoteFeedbackReadDTO]:
    feedback = await QuoteService(uow).list_feedback(quote_id)
    if feedback is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    return feedback


@router.post("/{quote_id}/feedback", status_code=status.HTTP_201_CREATED)
async def add_quote_feedback(
    quote_id: int,
    payload: QuoteFeedbackCreateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> QuoteFeedbackReadDTO:
    try:
        feedback = await QuoteService(uow).add_feedback(quote_id, user, payload)
    except QuoteFeedbackConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except QuoteFeedbackSectionUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    if feedback is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    return feedback


@router.post("/{quote_id}/decision")
async def preview_quote_decision(
    quote_id: int,
    payload: QuoteDecisionInputDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> QuoteDecisionDTO:
    quote = await get_quote(quote_id, uow, user)
    return evaluate_quote(quote.request, quote.result, payload, quote.status)


@router.get("/{quote_id}/calendar-plan")
async def preview_quote_calendar(
    quote_id: int,
    response: Response,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    earliest_start: AwareDatetime | None = None,
    horizon_days: Annotated[int | None, Query(ge=1, le=365)] = None,
) -> QuoteCalendarPlanDTO:
    require_production_access(user)
    response.headers["Cache-Control"] = "no-store"
    quote = await get_quote(quote_id, uow, user)
    with _quote_calendar_errors():
        return await QuoteCalendarService(uow).preview(
            quote, earliest_start, horizon_days
        )


@router.get("/{quote_id}/calendar-booking")
async def get_quote_calendar_booking(
    quote_id: int,
    response: Response,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> QuoteCalendarBookingDTO | None:
    response.headers["Cache-Control"] = "no-store"
    with _quote_calendar_errors():
        return await QuoteCalendarService(uow).get_booking(quote_id)


@router.post("/{quote_id}/calendar-booking", status_code=status.HTTP_201_CREATED)
async def confirm_quote_calendar_booking(
    quote_id: int,
    payload: QuoteCalendarConfirmDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: CalendarEditor,
) -> QuoteCalendarBookingDTO:
    require_production_access(user)
    with _quote_calendar_errors():
        return await QuoteCalendarService(uow).confirm(quote_id, payload, user.id)


@router.delete("/{quote_id}/calendar-booking", status_code=status.HTTP_204_NO_CONTENT)
async def release_quote_calendar_booking(
    quote_id: int,
    version: UUID,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: CalendarEditor,
) -> None:
    with _quote_calendar_errors():
        await QuoteCalendarService(uow).release(quote_id, version)


@router.get("/{quote_id}/export.xlsx")
async def export_quote_xlsx(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
    include_stock_options: bool = False,
) -> Response:
    quote = await QuoteService(uow).get(quote_id)
    if quote is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
    content = build_quote_xlsx(quote, include_stock_options=include_stock_options)
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="quote_{quote_id}.xlsx"'
        },
    )


@router.delete("/{quote_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_quote(
    quote_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> None:
    try:
        deleted = await QuoteService(uow).delete(
            quote_id, user.id, user.role == UserRole.ADMIN
        )
    except QuotePermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Удалять можно только свои расчёты (или все — для ADMIN)",
        ) from exc
    except QuoteHasBooking as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if deleted is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Расчёт не найден"
        )
