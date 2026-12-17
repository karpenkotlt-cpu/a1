"""Persist quote status and drawing declarations.

Revision ID: 6cc3a1e57b04
Revises: d073e15b6c24
"""

import sqlalchemy as sa
from alembic import op

revision = "6cc3a1e57b04"
down_revision = "d073e15b6c24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "quotes",
        sa.Column(
            "status", sa.String(length=10), server_default="final", nullable=False
        ),
    )
    op.add_column("quotes", sa.Column("route_declarations", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("quotes", "route_declarations")
    op.drop_column("quotes", "status")
