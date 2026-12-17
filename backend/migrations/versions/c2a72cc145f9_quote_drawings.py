"""Вложения JPG/PNG и слепок подтверждённых требований в КП."""

import sqlalchemy as sa
from alembic import op

revision = "c2a72cc145f9"
down_revision = "793a1cbee54d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "drawing_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(16), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("confirmed_requirements", sa.JSON(none_as_null=True), nullable=True),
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
    with op.batch_alter_table("quotes") as batch:
        batch.add_column(sa.Column("drawing_id", sa.Uuid(), nullable=True))
        batch.add_column(
            sa.Column(
                "drawing_requirements_snapshot",
                sa.JSON(none_as_null=True),
                nullable=True,
            )
        )
        batch.create_foreign_key(
            "fk_quotes_drawing_id", "drawing_documents", ["drawing_id"], ["id"]
        )
        batch.create_index("ix_quotes_drawing_id", ["drawing_id"])


def downgrade() -> None:
    with op.batch_alter_table("quotes") as batch:
        batch.drop_index("ix_quotes_drawing_id")
        batch.drop_constraint("fk_quotes_drawing_id", type_="foreignkey")
        batch.drop_column("drawing_requirements_snapshot")
        batch.drop_column("drawing_id")
    op.drop_table("drawing_documents")
