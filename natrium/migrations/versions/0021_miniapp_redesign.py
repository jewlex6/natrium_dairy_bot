"""Сложность уровней, изученные материалы и формулировка «ещё не готов»."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

# Сложность по позиции уровня внутри направления: [1,1,2,2,3,3,4,5], дальше 5.
DIFFICULTY_BY_POSITION = (1, 1, 2, 2, 3, 3, 4, 5)

# Прежний seed-текст → новый. Меняются только строки, равные прежнему тексту.
TEXTS = {
    "content.preparing": ("⏳ готовится: {title}", "⏳ ещё не готов: {title}"),
    "content.deep_preparing": ("Материал готовится.", "Материал ещё не готов."),
    "lib.item_preparing": (
        "⏳ <b>{title}</b>\n\nМатериал готовится.", "⏳ <b>{title}</b>\n\nМатериал ещё не готов.",
    ),
    "lib.empty": ("Материалы по теме готовятся.", "Материалы по теме ещё не готовы."),
    "progress.tips.no_materials": (
        "• Материалы для этого задания готовятся.", "• Материалы для этого задания ещё не готовы.",
    ),
}


def _rename_texts(old_index: int, new_index: int) -> None:
    bind = op.get_bind()
    for key, pair in TEXTS.items():
        old, new = pair[old_index], pair[new_index]
        bind.execute(
            sa.text(
                "UPDATE bot_texts SET body = :new, "
                "seed_snapshot = CASE WHEN seed_snapshot IS NOT NULL AND seed_snapshot ->> 'body' = :old "
                "THEN jsonb_set(seed_snapshot, '{body}', to_jsonb(CAST(:new AS text))) ELSE seed_snapshot END "
                "WHERE key = :key AND body = :old"
            ),
            {"key": key, "old": old, "new": new},
        )


def upgrade() -> None:
    op.add_column("levels", sa.Column("difficulty", sa.SmallInteger(), nullable=False, server_default=sa.text("1")))
    cases = " ".join(f"WHEN {i} THEN {value}" for i, value in enumerate(DIFFICULTY_BY_POSITION, 1))
    op.execute(f"UPDATE levels SET difficulty = CASE WHEN position > 8 THEN 5 ELSE CASE position {cases} END END")
    op.create_check_constraint(op.f("ck_levels_difficulty_range"), "levels", "difficulty BETWEEN 1 AND 5")
    op.create_table(
        "content_progress",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("content_item_id", sa.BigInteger(), nullable=False),
        sa.Column("studied_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"], name=op.f("fk_content_progress_user_id_telegram_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["content_item_id"], ["content_items.id"],
            name=op.f("fk_content_progress_content_item_id_content_items"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "content_item_id", name=op.f("pk_content_progress")),
    )
    _rename_texts(0, 1)


def downgrade() -> None:
    _rename_texts(1, 0)
    op.drop_table("content_progress")
    op.drop_constraint(op.f("ck_levels_difficulty_range"), "levels", type_="check")
    op.drop_column("levels", "difficulty")
