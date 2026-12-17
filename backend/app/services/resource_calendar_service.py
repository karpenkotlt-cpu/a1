from collections import defaultdict
from collections.abc import Collection, Mapping

from app.db.models import WorkCenterCalendarEntry
from app.domain.dto.resource_calendar import (
    CalendarEntryCreateDTO,
    CalendarEntryDTO,
    CalendarEntryUpdateDTO,
    CalendarPeriodDTO,
    CenterCalendarDTO,
)
from app.domain.engine.resource_calendar import (
    calendar_minutes,
    covered_by_shifts,
    in_utc,
)
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change


class CalendarNotFound(Exception):
    pass


class CalendarConflict(Exception):
    pass


class CalendarPermissionError(Exception):
    pass


def _entry(row: WorkCenterCalendarEntry) -> CalendarEntryDTO:
    return CalendarEntryDTO.model_validate(
        {
            "id": row.id,
            "work_center_id": row.work_center_id,
            "kind": row.kind,
            "starts_at": in_utc(row.starts_at),
            "ends_at": in_utc(row.ends_at),
            "label": row.label,
            "booked_quote_id": row.booked_quote_id,
        }
    )


class ResourceCalendarService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow
        self._entries = uow.resource_calendar

    async def _within(
        self, center_ids: Collection[int], period: CalendarPeriodDTO
    ) -> list[CalendarEntryDTO]:
        rows = await self._entries.overlapping(
            center_ids, period.starts_at, period.ends_at
        )
        return [_entry(row) for row in rows]

    async def read(
        self, center_id: int, period: CalendarPeriodDTO
    ) -> CenterCalendarDTO:
        if await self._uow.work_centers.get(center_id) is None:
            raise CalendarNotFound("Станок не найден.")
        entries = await self._within([center_id], period)
        return CenterCalendarDTO(
            period=period, minutes=calendar_minutes(period, entries), entries=entries
        )

    async def read_for_route(
        self, center_ids: Mapping[str, int], period: CalendarPeriodDTO
    ) -> dict[str, list[CalendarEntryDTO]]:
        codes = {center_id: code for code, center_id in center_ids.items()}
        assigned: dict[str, list[CalendarEntryDTO]] = defaultdict(list)
        for row in await self._within(codes.keys(), period):
            assigned[codes[row.work_center_id]].append(row)
        return dict(assigned)

    @staticmethod
    def _check_permissions(kind: str, role: UserRole) -> None:
        if role != UserRole.ADMIN and (
            kind == "shift" or role != UserRole.TECHNOLOGIST
        ):
            raise CalendarPermissionError(
                "Для изменения смены нужны права администратора."
            )

    async def _locked_entry(
        self, entry_id: int, role: UserRole
    ) -> WorkCenterCalendarEntry:
        center_id = await self._entries.center_id_for(entry_id)
        if center_id is not None:
            await self._entries.lock_center(center_id)
        row = await self._uow.session.get(WorkCenterCalendarEntry, entry_id)
        if row is None:
            raise CalendarNotFound("Интервал календаря не найден.")
        self._check_permissions(row.kind, role)
        if row.booked_quote_id is not None:
            raise CalendarConflict("Интервал входит в бронь. Снимите её из отчёта КП.")
        return row

    async def _validate_interval(
        self,
        center_id: int,
        kind: str,
        period: CalendarPeriodDTO,
        *,
        existing_id: int | None = None,
    ) -> None:
        others = [
            row
            for row in await self._within([center_id], period)
            if row.id != existing_id
        ]
        if any(row.kind == kind for row in others):
            message = (
                "Интервал пересекается с другой сменой этого станка."
                if kind == "shift"
                else "Станок уже занят в этом интервале."
            )
            raise CalendarConflict(message)
        if kind == "occupied" and not covered_by_shifts(
            period, (row for row in others if row.kind == "shift")
        ):
            raise CalendarConflict(
                "Интервал занятости должен быть в рабочее время станка."
            )

    async def _check_shift_change(
        self, old: CalendarEntryDTO, replacement: CalendarPeriodDTO | None
    ) -> None:
        occupied = [
            row
            for row in await self._within([old.work_center_id], old)
            if row.kind == "occupied"
        ]
        if not occupied:
            return
        relevant_period = CalendarPeriodDTO(
            starts_at=min(row.starts_at for row in occupied),
            ends_at=max(row.ends_at for row in occupied),
        )
        shifts: list[CalendarPeriodDTO] = [
            row
            for row in await self._within([old.work_center_id], relevant_period)
            if row.kind == "shift" and row.id != old.id
        ]
        if replacement is not None:
            shifts.append(replacement)
        if any(not covered_by_shifts(row, shifts) for row in occupied):
            raise CalendarConflict(
                "После изменения занятость выйдет за рабочее время станка."
            )

    async def _save_change(
        self, row: WorkCenterCalendarEntry, action: str
    ) -> CalendarEntryDTO:
        saved = _entry(row)
        log_nsi_change(
            self._uow.session,
            "resource_calendar",
            saved.id,
            {"action": action, **saved.model_dump(mode="json")},
        )
        await self._uow.commit()
        return saved

    async def create(
        self, dto: CalendarEntryCreateDTO, role: UserRole
    ) -> CalendarEntryDTO:
        self._check_permissions(dto.kind, role)
        center = await self._entries.lock_center(dto.work_center_id)
        if center is None or not center.is_active:
            raise CalendarNotFound("Действующий станок не найден.")
        await self._validate_interval(center.id, dto.kind, dto)
        row = WorkCenterCalendarEntry(**dto.model_dump())
        self._uow.session.add(row)
        await self._uow.session.flush()
        return await self._save_change(row, "create")

    async def update(
        self, entry_id: int, dto: CalendarEntryUpdateDTO, role: UserRole
    ) -> CalendarEntryDTO:
        row = await self._locked_entry(entry_id, role)
        await self._validate_interval(
            row.work_center_id, row.kind, dto, existing_id=row.id
        )
        if row.kind == "shift":
            await self._check_shift_change(_entry(row), dto)
        row.starts_at, row.ends_at, row.label = dto.starts_at, dto.ends_at, dto.label
        return await self._save_change(row, "update")

    async def delete(self, entry_id: int, role: UserRole) -> None:
        row = await self._locked_entry(entry_id, role)
        if row.kind == "shift":
            await self._check_shift_change(_entry(row), None)
        await self._uow.session.delete(row)
        await self._save_change(row, "delete")
