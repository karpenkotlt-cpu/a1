from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.models.base import Base, TimestampMixin
from app.db.models.drawing import DrawingDocument
from app.db.models.user import User
from app.domain.dto.quote import QuoteFeedbackStatus, QuoteStatus
from app.domain.dto.recommendation import ReportSection


class Quote(Base, TimestampMixin):
    __tablename__ = "quotes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    project_id: Mapped[str] = mapped_column(String(36))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    material_id: Mapped[int | None] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL"), default=None
    )
    batch_size: Mapped[int] = mapped_column(Integer)
    price_per_part: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    batch_total_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    request_snapshot: Mapped[dict[str, object]] = mapped_column(JSON)
    result_snapshot: Mapped[dict[str, object]] = mapped_column(JSON)
    status: Mapped[QuoteStatus] = mapped_column(String(10), server_default="final")
    route_declarations: Mapped[dict[str, object] | None] = mapped_column(
        JSON, nullable=True
    )
    drawing_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("drawing_documents.id", name="fk_quotes_drawing_id"), index=True
    )
    drawing_requirements_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    # P2 «Что-если»: снапшот базового варианта (null — не зафиксирован)
    baseline_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSON, nullable=True, default=None
    )
    # Этап 3 (ТЭО/Go-No-Go): управленческие параметры заказа — проходят
    # на совещание руководства и не зависят от обновления справочников
    target_price_per_unit: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), default=None
    )
    margin_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("25.00"))
    rates_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSON, nullable=True, default=None
    )

    author: Mapped[User] = relationship()
    drawing: Mapped[DrawingDocument | None] = relationship(lazy="raise")


class QuoteFeedback(Base):
    __tablename__ = "quote_feedback"
    __table_args__ = (
        UniqueConstraint(
            "quote_id",
            "author_id",
            "submission_id",
            name="uq_quote_feedback_submission",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    submission_id: Mapped[UUID]
    report_version: Mapped[str] = mapped_column(String(64))
    section: Mapped[ReportSection] = mapped_column(String(24))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    status: Mapped[QuoteFeedbackStatus] = mapped_column(
        String(16), server_default="new"
    )
    review_version: Mapped[int] = mapped_column(Integer, server_default="0")
    reply_message: Mapped[str | None] = mapped_column(Text)
    reply_author_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_quote_feedback_reply_author")
    )
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    author: Mapped[User] = relationship(foreign_keys=[author_id], lazy="raise")
    reply_author: Mapped[User | None] = relationship(
        foreign_keys=[reply_author_id], lazy="raise"
    )
