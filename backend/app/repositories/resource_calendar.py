from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import QuoteCalendarBooking, WorkCenter, WorkCenterCalendarEntry


class ResourceCalendarRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def overlapping(
        self, center_ids: Collection[int], starts_at: datetime, ends_at: datetime
    ) -> Sequence[WorkCenterCalendarEntry]:
        if not center_ids:
            return []
        rows = await self._session.scalars(
            select(WorkCenterCalendarEntry)
            .where(
                WorkCenterCalendarEntry.work_center_id.in_(center_ids),
                WorkCenterCalendarEntry.starts_at < ends_at,
                WorkCenterCalendarEntry.ends_at > starts_at,
            )
            .order_by(
                WorkCenterCalendarEntry.work_center_id,
                WorkCenterCalendarEntry.starts_at,
                WorkCenterCalendarEntry.id,
            )
        )
        return rows.all()

    async def center_id_for(self, entry_id: int) -> int | None:
        return await self._session.scalar(
            select(WorkCenterCalendarEntry.work_center_id).where(
                WorkCenterCalendarEntry.id == entry_id
            )
        )

    async def lock_center(self, center_id: int) -> WorkCenter | None:
        rows = await self.lock_centers([center_id])
        return rows[0] if rows else None

    async def lock_centers(self, center_ids: Collection[int]) -> Sequence[WorkCenter]:
        if not center_ids:
            return ()
        return (
            await self._session.scalars(
                select(WorkCenter)
                .where(WorkCenter.id.in_(center_ids))
                .order_by(WorkCenter.id)
                .with_for_update()
            )
        ).all()

    async def get_booking(self, quote_id: int) -> QuoteCalendarBooking | None:
        return await self._session.get(QuoteCalendarBooking, quote_id)

    async def booked_center_ids(self, quote_id: int) -> Sequence[int]:
        return (
            await self._session.scalars(
                select(WorkCenterCalendarEntry.work_center_id)
                .where(WorkCenterCalendarEntry.booked_quote_id == quote_id)
                .distinct()
            )
        ).all()

    async def delete_booked_entries(self, quote_id: int) -> None:
        await self._session.execute(
            delete(WorkCenterCalendarEntry).where(
                WorkCenterCalendarEntry.booked_quote_id == quote_id
            )
        )
