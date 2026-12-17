"""Share the NSI revision across calculation workers."""

import sqlalchemy as sa
from alembic import op

revision = "51c9f11337a4"
down_revision = "e0b28b96af15"
branch_labels = None
depends_on = None


def upgrade() -> None:
    revisions = op.create_table(
        "nsi_revision",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False),
    )
    op.bulk_insert(revisions, [{"id": 1, "revision": 0}])
    op.add_column("nsi_audit_log", sa.Column("revision", sa.BigInteger))


def downgrade() -> None:
    op.drop_column("nsi_audit_log", "revision")
    op.drop_table("nsi_revision")
