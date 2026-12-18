"""Версии пакета данных ADEM90 и его таблицы в PostgreSQL.

Пакет загружается в базу как черновик: таблицы и строки выгрузок хранятся
без изменений к схеме проекта. Опубликованная версия — единственная; расчёт
читает только её. Публикация меняет общую ревизию НСИ.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy import Enum as SaEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, TimestampMixin
from app.db.models.enums import AdemPackageStatus


class AdemPackage(Base, TimestampMixin):
    __tablename__ = "adem_packages"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(120), unique=True)
    status: Mapped[AdemPackageStatus] = mapped_column(
        SaEnum(AdemPackageStatus, native_enum=False, length=20),
        default=AdemPackageStatus.DRAFT,
    )
    content_sha256: Mapped[str] = mapped_column(String(64))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    source_build: Mapped[str] = mapped_column(String(80), default="")
    table_count: Mapped[int] = mapped_column(Integer, default=0)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    nsi_revision: Mapped[int | None] = mapped_column(BigInteger, default=None)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class AdemTable(Base):
    __tablename__ = "adem_tables"
    __table_args__ = (
        UniqueConstraint("package_id", "source_path", "name", name="uq_adem_table"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(
        ForeignKey("adem_packages.id", ondelete="CASCADE"), index=True
    )
    source_path: Mapped[str] = mapped_column(String(400))
    source_sha256: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer)
    key_columns: Mapped[list[str]] = mapped_column(JSON, default=list)
    columns: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    content_sha256: Mapped[str] = mapped_column(String(64))


class AdemRow(Base):
    __tablename__ = "adem_rows"
    __table_args__ = (UniqueConstraint("table_id", "row_no", name="uq_adem_row"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    table_id: Mapped[int] = mapped_column(
        ForeignKey("adem_tables.id", ondelete="CASCADE"), index=True
    )
    row_no: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class AdemBinding(Base, TimestampMixin):
    """Подтверждённая связь объекта НСИ со строкой опубликованного пакета.

    Технические поля строки ADEM сохраняются в привязке: расчёт читает их без
    обращения к пакету, а смена версии пакета не меняет уже подтверждённое.
    """

    __tablename__ = "adem_bindings"
    __table_args__ = (
        UniqueConstraint(
            "entity", "entity_id", "table_name", "row_key", name="uq_adem_binding"
        ),
        Index("ix_adem_binding_entity", "entity", "entity_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # material | work_center | tool | assortment
    entity: Mapped[str] = mapped_column(String(20))
    entity_id: Mapped[int] = mapped_column(Integer)
    package_id: Mapped[int | None] = mapped_column(
        ForeignKey("adem_packages.id", ondelete="SET NULL"), default=None
    )
    source_path: Mapped[str] = mapped_column(String(400))
    table_name: Mapped[str] = mapped_column(String(200))
    row_key: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="")
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confirmed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
