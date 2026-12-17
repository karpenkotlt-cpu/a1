"""Журнал изменений нормативно-справочной информации (audit trail).

«Честность маршрута», Этап 4: кто/когда/что менял в справочниках —
ставки, коэффициенты, корзины. Технолог может обосновать любое число
КП: цифры не «плывут» бесследно (плюс заморозка rates_snapshot в КП).
"""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base


class NsiRevision(Base):
    __tablename__ = "nsi_revision"

    id: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)


class NsiAuditLog(Base):
    __tablename__ = "nsi_audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    user_email: Mapped[str] = mapped_column(String(200), default="")
    entity: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[int | None] = mapped_column(Integer, default=None)
    revision: Mapped[int | None] = mapped_column(BigInteger)
    changes: Mapped[dict[str, str | int | float | bool | None]] = mapped_column(
        JSON, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
