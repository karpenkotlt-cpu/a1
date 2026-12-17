"""nsi_audit_log table (audit trail of master data changes)

Revision ID: c9d5e8a31f07
Revises: b8e4d2f70a91
Create Date: 2026-11-15 17:05:00.000000

«Честность маршрута», Этап 4: журнал изменений НСИ — кто/когда/что
менял в справочниках (ставки/коэффициенты/корзины). Дополняет заморозку
rates_snapshot в КП: любые сдвиги цифр объяснимы.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c9d5e8a31f07"
down_revision: Union[str, Sequence[str], None] = "b8e4d2f70a91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "nsi_audit_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("user_email", sa.String(200), nullable=False, server_default=""),
        sa.Column("entity", sa.String(50), nullable=False),
        sa.Column("entity_id", sa.Integer, nullable=True),
        sa.Column("changes", sa.JSON, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_nsi_audit_log_created_at", "nsi_audit_log", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_nsi_audit_log_created_at", table_name="nsi_audit_log")
    op.drop_table("nsi_audit_log")
