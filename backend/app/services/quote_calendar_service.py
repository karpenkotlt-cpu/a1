import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from app.db.models import QuoteCalendarBooking, WorkCenterCalendarEntry
from app.domain.dto.quote import QuoteDetailDTO
from app.domain.dto.resource_calendar import (
    CalendarPeriodDTO,
    QuoteCalendarBookingDTO,
    QuoteCalendarConfirmDTO,
    QuoteCalendarPlanDTO,
)
from app.domain.engine.aps import INTER_OPERATION_MINUTES
from app.domain.engine.calendar_planning import plan_machine_setups
from app.domain.engine.resource_calendar import SHOP_TIME_ZONE, calendar_period, in_utc
from app.domain.engine.separate_costing import sum_known
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change
from app.services.quote_service import QuoteService
from app.services.resource_calendar_service import (
    CalendarConflict,
    CalendarNotFound,
    ResourceCalendarService,
)


class QuoteCalendarUnavailable(Exception):
    pass


def _booking_result(row: QuoteCalendarBooking) -> QuoteCalendarBookingDTO:
    return QuoteCalendarBookingDTO(
        version=row.version,
        created_at=in_utc(row.created_at),
        plan=QuoteCalendarPlanDTO.model_validate(row.plan_snapshot),
    )


class QuoteCalendarService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def preview(
        self,
        quote: QuoteDetailDTO,
        earliest_start: datetime | None,
        horizon_days: int | None,
    ) -> QuoteCalendarPlanDTO:
        booking = await self._uow.resource_calendar.get_booking(quote.id)
        plan, _ = await self._build_plan(quote, earliest_start, horizon_days, booking)
        return plan

    async def _build_plan(
        self,
        quote: QuoteDetailDTO,
        earliest_start: datetime | None,
        horizon_days: int | None,
        booking: QuoteCalendarBooking | None,
        *,
        lock_centers: bool = False,
    ) -> tuple[QuoteCalendarPlanDTO, dict[str, int]]:
        report = quote.result.report
        if (
            report is None
            or report.separate_cost is None
            or report.stepped_shaft is None
            or not report.stepped_shaft.steps
        ):
            raise QuoteCalendarUnavailable(
                "Для календарного плана требуется раздельный расчёт с маршрутом."
            )
        planning_time = datetime.now(UTC)
        start = earliest_start or planning_time
        days = horizon_days or quote.request.capacity_horizon_days
        try:
            horizon = calendar_period(
                days,
                start.astimezone(SHOP_TIME_ZONE).date(),
            )
            period = CalendarPeriodDTO(starts_at=start, ends_at=horizon.ends_at)
        except (OverflowError, ValueError) as exc:
            raise QuoteCalendarUnavailable("Дата вне диапазона календаря.") from exc

        route = report.stepped_shaft.steps
        costs = report.separate_cost
        codes = {
            step.assigned_resource.center_code
            for step in route
            if step.assigned_resource
        }
        centers = await self._uow.work_centers.get_active_by_codes(
            codes, for_update=lock_centers
        )
        center_ids = {center.code: center.id for center in centers}
        entries = await ResourceCalendarService(self._uow).read_for_route(
            center_ids, period
        )
        time_plan = costs.time_plan
        transfer_pause = Decimal(
            str(
                time_plan.pause_per_transition_minutes
                if time_plan
                else INTER_OPERATION_MINUTES
            )
        )
        setups, issue = plan_machine_setups(
            route,
            costs.time,
            quote.batch_size,
            period,
            {code: entries.get(code, []) for code in center_ids},
            transfer_pause,
        )
        manual_minutes = sum_known(
            line.minutes_per_part * quote.batch_size
            if line.minutes_per_part is not None
            else None
            for line in costs.time
            if line.setup_number is None
            and line.center_code is None
            and not line.is_setup
        )
        plan = QuoteCalendarPlanDTO(
            period=period,
            planning_time=planning_time,
            horizon_days=days,
            batch_size=quote.batch_size,
            setups=setups,
            issue=issue,
            transfer_pause_minutes=transfer_pause,
            manual_work_minutes=manual_minutes,
            cooperation_lead_days=(
                time_plan.cooperation_lead_days
                if time_plan
                else quote.result.cooperation_lead_days or 0
            ),
        )
        version_input = {
            "quote_id": quote.id,
            "report_version": quote.report_version,
            "booking_version": str(booking.version) if booking else None,
            "center_ids": center_ids,
            "plan": plan.model_dump(
                mode="json", exclude={"planning_time", "plan_version"}
            ),
        }
        canonical = json.dumps(version_input, sort_keys=True, separators=(",", ":"))
        plan.plan_version = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return plan, center_ids

    async def get_booking(self, quote_id: int) -> QuoteCalendarBookingDTO | None:
        if await self._uow.quotes.get(quote_id) is None:
            raise CalendarNotFound("Расчёт не найден.")
        booking = await self._uow.resource_calendar.get_booking(quote_id)
        if booking is None or booking.released_at is not None:
            return None
        return _booking_result(booking)

    async def confirm(
        self, quote_id: int, request: QuoteCalendarConfirmDTO, actor_id: int
    ) -> QuoteCalendarBookingDTO:
        # Блокировка КП предшествует блокировкам станков в обеих операциях записи.
        quote = await QuoteService(self._uow).get(quote_id, for_update=True)
        if quote is None:
            raise CalendarNotFound("Расчёт не найден.")
        booking = await self._uow.resource_calendar.get_booking(quote_id)
        if booking is not None and booking.released_at is None:
            saved = _booking_result(booking)
            if saved.plan.plan_version == request.expected_plan_version:
                return saved
            raise CalendarConflict("Станки для этого КП уже забронированы.")

        plan, center_ids = await self._build_plan(
            quote,
            request.earliest_start,
            request.horizon_days,
            booking,
            lock_centers=True,
        )
        if plan.plan_version != request.expected_plan_version:
            raise CalendarConflict("Календарный план изменился. Подберите окна заново.")
        if plan.issue is not None:
            raise QuoteCalendarUnavailable("Для бронирования разместите всю партию.")

        entries: list[WorkCenterCalendarEntry] = []
        for setup in plan.setups:
            title = (
                "Отрезка"
                if setup.setup_number == 0
                else f"Установ {setup.setup_number}"
            )
            entries.extend(
                WorkCenterCalendarEntry(
                    work_center_id=center_ids[setup.center_code],
                    kind="occupied",
                    starts_at=series.starts_at,
                    ends_at=series.ends_at,
                    label=f"{title} · детали {series.first_part}–{series.last_part}",
                    booked_quote_id=quote_id,
                )
                for series in setup.series
                if series.ends_at > series.starts_at
            )
        if not entries:
            raise QuoteCalendarUnavailable(
                "Для бронирования нужны станочные интервалы."
            )
        if booking is None:
            booking = QuoteCalendarBooking(quote_id=quote_id)
            self._uow.session.add(booking)
        booking.version = uuid4()
        booking.author_id = actor_id
        booking.report_version = quote.report_version
        booking.plan_snapshot = plan.model_dump(mode="json")
        booking.created_at = datetime.now(UTC)
        booking.released_at = None
        await self._uow.session.flush()
        self._uow.session.add_all(entries)
        self._audit(booking, "confirm")
        await self._uow.commit()
        return _booking_result(booking)

    async def release(self, quote_id: int, version: UUID) -> None:
        if await self._uow.quotes.lock(quote_id) is None:
            raise CalendarNotFound("Расчёт не найден.")
        calendar = self._uow.resource_calendar
        booking = await calendar.get_booking(quote_id)
        if booking is None or booking.released_at is not None:
            return
        if booking.version != version:
            raise CalendarConflict("Бронь изменилась. Обновите отчёт КП.")
        await calendar.lock_centers(await calendar.booked_center_ids(quote_id))
        await calendar.delete_booked_entries(quote_id)
        booking.released_at = datetime.now(UTC)
        self._audit(booking, "release")
        await self._uow.commit()

    def _audit(self, booking: QuoteCalendarBooking, action: str) -> None:
        log_nsi_change(
            self._uow.session,
            "quote_calendar_booking",
            booking.quote_id,
            {
                "action": action,
                "booking_version": str(booking.version),
                "report_version": booking.report_version,
                "plan_version": booking.plan_snapshot.get("plan_version"),
            },
        )
