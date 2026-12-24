"""Ключи материалов сида, удалённых в админке."""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deleted_content_items",
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_deleted_content_items")),
    )


def downgrade() -> None:
    op.drop_table("deleted_content_items")
