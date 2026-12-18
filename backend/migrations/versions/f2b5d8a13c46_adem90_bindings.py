"""adem90 bindings (confirmed links between NSI objects and package rows)

Revision ID: f2b5d8a13c46
Revises: e1a4c7d90b12
Create Date: 2026-12-17 20:10:00.000000

Привязка объекта НСИ (материал, рабочий центр, позиция реестра инструмента,
сортамент) к строке опубликованной версии пакета ADEM. Технические поля
строки хранятся в привязке, поэтому расчёт не зависит от файлов пакета.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2b5d8a13c46"
down_revision: str | Sequence[str] | None = "e1a4c7d90b12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "adem_bindings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entity", sa.String(20), nullable=False),
        sa.Column("entity_id", sa.Integer, nullable=False),
        sa.Column(
            "package_id",
            sa.Integer,
            sa.ForeignKey("adem_packages.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_path", sa.String(400), nullable=False),
        sa.Column("table_name", sa.String(200), nullable=False),
        sa.Column("row_key", sa.Integer, nullable=False),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("fields", sa.JSON, nullable=False),
        sa.Column(
            "confirmed_by_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "entity", "entity_id", "table_name", "row_key", name="uq_adem_binding"
        ),
    )
    op.create_index("ix_adem_binding_entity", "adem_bindings", ["entity", "entity_id"])


def downgrade() -> None:
    op.drop_index("ix_adem_binding_entity", table_name="adem_bindings")
    op.drop_table("adem_bindings")
