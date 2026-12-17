from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.capacity import DEFAULT_CAPACITY_HORIZON_DAYS
from app.domain.dto.resource_calendar import (
    CalendarEntryCreateDTO,
    CalendarEntryDTO,
    CalendarEntryUpdateDTO,
    CenterCalendarDTO,
)
from app.domain.engine.resource_calendar import calendar_period
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.resource_calendar_service import (
    CalendarConflict,
    CalendarNotFound,
    CalendarPermissionError,
    ResourceCalendarService,
)

router = APIRouter(prefix="/resource-calendar", tags=["resource-calendar"])
CalendarEditor = Annotated[
    User, Depends(require_roles(UserRole.ADMIN, UserRole.TECHNOLOGIST))
]
CalendarUow = Annotated[UnitOfWork, Depends(get_uow)]


@contextmanager
def _calendar_errors() -> Iterator[None]:
    try:
        yield
    except CalendarNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CalendarConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CalendarPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("")
async def read_calendar(
    uow: CalendarUow,
    user: Annotated[User, Depends(get_current_user)],
    work_center_id: Annotated[int, Query(gt=0)],
    from_date: date | None = None,
    horizon_days: Annotated[int, Query(ge=1, le=365)] = DEFAULT_CAPACITY_HORIZON_DAYS,
) -> CenterCalendarDTO:
    try:
        period = calendar_period(horizon_days, from_date)
    except (OverflowError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail="Дата вне диапазона календаря."
        ) from exc
    with _calendar_errors():
        return await ResourceCalendarService(uow).read(work_center_id, period)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_calendar_entry(
    payload: CalendarEntryCreateDTO, uow: CalendarUow, user: CalendarEditor
) -> CalendarEntryDTO:
    with _calendar_errors():
        return await ResourceCalendarService(uow).create(payload, user.role)


@router.patch("/{entry_id}")
async def update_calendar_entry(
    entry_id: int,
    payload: CalendarEntryUpdateDTO,
    uow: CalendarUow,
    user: CalendarEditor,
) -> CalendarEntryDTO:
    with _calendar_errors():
        return await ResourceCalendarService(uow).update(entry_id, payload, user.role)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_calendar_entry(
    entry_id: int, uow: CalendarUow, user: CalendarEditor
) -> None:
    with _calendar_errors():
        await ResourceCalendarService(uow).delete(entry_id, user.role)
