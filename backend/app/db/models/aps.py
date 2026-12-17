from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, TimestampMixin


class ShopCapacityLoad(Base):
    __tablename__ = "shop_capacity_load"

    id: Mapped[int] = mapped_column(primary_key=True)
    work_center_group: Mapped[str] = mapped_column(String(50), unique=True)
    horizon_days: Mapped[int] = mapped_column(
        Integer, default=30, server_default=text("30")
    )
    total_fund_minutes: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    scheduled_minutes: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    utilization_rate: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 4),
        Computed("scheduled_minutes / NULLIF(total_fund_minutes, 0)", persisted=True),
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WorkCenterCalendarEntry(Base, TimestampMixin):
    __tablename__ = "work_center_calendar"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_center_calendar_time"),
        CheckConstraint(
            "kind in ('shift', 'occupied')", name="ck_center_calendar_kind"
        ),
        CheckConstraint(
            "booked_quote_id IS NULL OR kind = 'occupied'",
            name="ck_center_calendar_booking_kind",
        ),
        Index("ix_center_calendar_start", "work_center_id", "starts_at"),
        Index("ix_center_calendar_booked_quote", "booked_quote_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    work_center_id: Mapped[int] = mapped_column(ForeignKey("work_centers.id"))
    kind: Mapped[str] = mapped_column(String(12))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    label: Mapped[str | None] = mapped_column(String(160))
    booked_quote_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "quote_calendar_bookings.quote_id",
            name="fk_center_calendar_booking",
            ondelete="CASCADE",
        )
    )


class QuoteCalendarBooking(Base):
    __tablename__ = "quote_calendar_bookings"

    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"), primary_key=True)
    version: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    report_version: Mapped[str] = mapped_column(String(64))
    plan_snapshot: Mapped[dict[str, object]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
