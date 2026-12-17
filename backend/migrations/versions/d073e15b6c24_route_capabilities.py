"""Add per-operation machine and tooling capabilities.

Revision ID: d073e15b6c24
Revises: c9d5e8a31f07
"""

import sqlalchemy as sa
from alembic import op

revision = "d073e15b6c24"
down_revision = "c9d5e8a31f07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "work_centers", sa.Column("route_capabilities", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("work_centers", "route_capabilities")
