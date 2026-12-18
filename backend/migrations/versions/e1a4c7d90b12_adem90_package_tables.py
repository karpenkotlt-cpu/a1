"""adem90 package tables (versions, normalized tables and rows)

Revision ID: e1a4c7d90b12
Revises: d2b7f4c9e1a3
Create Date: 2026-12-17 18:30:00.000000

Пакет справочников ADEM 9.0: версия пакета (черновик → опубликована →
заменена), таблицы выгрузок с их схемой и строки без изменений к схеме
проекта. Публикация версии меняет общую ревизию НСИ.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1a4c7d90b12"
down_revision: str | Sequence[str] | None = "d2b7f4c9e1a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "adem_packages",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("version", sa.String(120), nullable=False, unique=True),
        sa.Column(
            "status",
            sa.Enum(
                "draft",
                "published",
                "retired",
                name="adempackagestatus",
                native_enum=False,
                length=20,
                create_constraint=False,
            ),
            nullable=False,
            server_default="draft",
        ),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("source_build", sa.String(80), nullable=False, server_default=""),
        sa.Column("table_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("row_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("report", sa.JSON, nullable=False),
        sa.Column("findings", sa.JSON, nullable=False),
        sa.Column("nsi_revision", sa.BigInteger, nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by_id",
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
    )

    op.create_table(
        "adem_tables",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "package_id",
            sa.Integer,
            sa.ForeignKey("adem_packages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_path", sa.String(400), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("key_columns", sa.JSON, nullable=False),
        sa.Column("columns", sa.JSON, nullable=False),
        sa.Column("row_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.UniqueConstraint("package_id", "source_path", "name", name="uq_adem_table"),
    )
    op.create_index("ix_adem_tables_package_id", "adem_tables", ["package_id"])

    op.create_table(
        "adem_rows",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "table_id",
            sa.Integer,
            sa.ForeignKey("adem_tables.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("row_no", sa.Integer, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.UniqueConstraint("table_id", "row_no", name="uq_adem_row"),
    )
    op.create_index("ix_adem_rows_table_id", "adem_rows", ["table_id"])


def downgrade() -> None:
    op.drop_index("ix_adem_rows_table_id", table_name="adem_rows")
    op.drop_table("adem_rows")
    op.drop_index("ix_adem_tables_package_id", table_name="adem_tables")
    op.drop_table("adem_tables")
    op.drop_table("adem_packages")
