"""Ключи операций анализа и происхождение КБЖУ ингредиентов."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_SOURCE_CHECK = "ck_diary_entry_items_valid_source"


def upgrade() -> None:
    op.create_table(
        "diary_analysis_operations",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "operation_id", name=op.f("pk_diary_analysis_operations")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_diary_analysis_operations_user_id_telegram_users"), ondelete="CASCADE",
        ),
    )
    op.drop_constraint(op.f(_SOURCE_CHECK), "diary_entry_items", type_="check")
    op.create_check_constraint(
        op.f(_SOURCE_CHECK), "diary_entry_items", "source IN ('manual', 'ai', 'legacy', 'label', 'reference')",
    )


def downgrade() -> None:
    # 0013 умеет читать эти позиции только с обобщённым источником ai.
    op.execute("UPDATE diary_entry_items SET source = 'ai' WHERE source IN ('label', 'reference')")
    op.execute("""
        UPDATE nutrition_drafts AS draft
        SET entry = jsonb_set(entry, '{items}', (
            SELECT jsonb_agg(
                CASE WHEN item->>'source' IN ('label', 'reference') THEN item || '{"source":"ai"}'::jsonb
                     ELSE item END
                ORDER BY position
            )
            FROM jsonb_array_elements(draft.entry->'items') WITH ORDINALITY AS items(item, position)
        ))
        WHERE entry->'items' @> '[{"source":"label"}]'::jsonb
           OR entry->'items' @> '[{"source":"reference"}]'::jsonb
    """)
    op.drop_constraint(op.f(_SOURCE_CHECK), "diary_entry_items", type_="check")
    op.create_check_constraint(op.f(_SOURCE_CHECK), "diary_entry_items", "source IN ('manual', 'ai', 'legacy')")
    op.drop_table("diary_analysis_operations")
