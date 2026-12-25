"""Мини-челленджи принадлежат уровням: по одному на направление в неделю, у уровня два места."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

# Раскладка прежнего каталога по уровням: (уровень, 1-я неделя, 2-я неделя), None — пропуск.
LAYOUT = (
    ("nutrition.vegetables", "challenge.01", "challenge.vegetable_variety"),
    ("nutrition.protein", "challenge.protein_shopping", "challenge.dairy"),
    ("nutrition.fats", "challenge.fat_shopping", "challenge.red_fish"),
    ("nutrition.plate", "challenge.plate_recipe", "challenge.04"),
    ("nutrition.water", "challenge.flavored_water", None),
    ("nutrition.meal_prep", "challenge.prep_recipe", "challenge.14"),
    ("nutrition.food_diary", "challenge.hunger_scale", "challenge.12"),
    ("nutrition.drinks", "challenge.09", None),
    ("nutrition.daily_portions", "challenge.08", "challenge.16"),
    ("sleep.wake_window_2h", "challenge.caffeine", None),
    ("sleep.duration_7h", "challenge.07", None),
    ("sleep.no_screens_30", "challenge.evening_ritual", None),
    ("sleep.consistent_bedtime", "challenge.13", None),
    ("sleep.duration_8h", "challenge.bedroom", None),
    ("activity.walk_20", "challenge.11", None),
    ("activity.strength_mini", "challenge.sitting_breaks", None),
    ("activity.walk_45", "challenge.active_weekend", None),
    ("activity.additional_training", "challenge.03", None),
    ("activity.walk_60", "challenge.10", None),
)
# Тексты, которых больше нет в реестрах.
UNUSED_KEYS = (
    "app.home.challenge_label", "app.home.challenge_note", "app.home.diary_title", "app.home.diary_text",
    "app.home.diary_open", "progress.week.challenge", "progress.btn.challenge", "progress.btn.challenge_done",
)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)
        for name in ("created_at", "updated_at")
    ]


def _fill_levels() -> None:
    """Места уже существующих уровней: текущий текст прежнего каталога, снимок — прежний заводской."""
    statement = sa.text("""
        INSERT INTO level_challenges (level_id, week, text, seed_snapshot)
        SELECT l.id, :week, m.text, CASE
            WHEN CAST(:key AS text) IS NULL THEN jsonb_build_object('text', NULL, 'points', 50)
            WHEN m.seed_snapshot ? 'text' THEN jsonb_build_object('text', m.seed_snapshot->>'text', 'points', 50)
        END
        FROM levels l LEFT JOIN mini_challenges m ON m.key = CAST(:key AS text)
        WHERE l.key = :level AND (CAST(:key AS text) IS NULL OR m.id IS NOT NULL)
    """)
    bind = op.get_bind()
    for level, *keys in LAYOUT:
        for week, key in enumerate(keys, 1):
            bind.execute(statement, {"level": level, "week": week, "key": key})


def upgrade() -> None:
    op.create_table(
        "level_challenges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("level_id", sa.Integer(), nullable=False),
        sa.Column("week", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.Text()),
        sa.Column("points", sa.Integer(), server_default=sa.text("50"), nullable=False),
        sa.Column("seed_snapshot", postgresql.JSONB()),
        *_timestamps(),
        sa.CheckConstraint("week IN (1, 2)", name=op.f("ck_level_challenges_week")),
        sa.CheckConstraint("points BETWEEN 1 AND 1000", name=op.f("ck_level_challenges_points_range")),
        sa.ForeignKeyConstraint(["level_id"], ["levels.id"], ondelete="CASCADE",
                                name=op.f("fk_level_challenges_level_id_levels")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_level_challenges")),
        sa.UniqueConstraint("level_id", "week", name="uq_level_challenges_level_week"),
    )
    _fill_levels()

    # Прежние отметки относятся к питанию: по нему и выбирался челлендж.
    op.add_column("challenge_completions", sa.Column("direction_code", sa.String(16)))
    op.add_column("challenge_completions", sa.Column("level_id", sa.Integer()))
    op.add_column("challenge_completions", sa.Column("text", sa.Text()))
    op.add_column("challenge_completions", sa.Column("points", sa.Integer()))
    op.execute("""
        UPDATE challenge_completions c SET direction_code = 'nutrition', points = 50, text = COALESCE(
            (SELECT s.text FROM challenge_selections s
             WHERE s.user_id = c.user_id AND s.program_week = c.program_week),
            (SELECT m.text FROM mini_challenges m WHERE m.position = c.challenge_position),
            '')
    """)
    for column in ("direction_code", "text", "points"):
        op.alter_column("challenge_completions", column, nullable=False)
    op.create_foreign_key(
        op.f("fk_challenge_completions_direction_code_directions"), "challenge_completions", "directions",
        ["direction_code"], ["code"], ondelete="RESTRICT")
    op.create_foreign_key(
        op.f("fk_challenge_completions_level_id_levels"), "challenge_completions", "levels",
        ["level_id"], ["id"], ondelete="SET NULL")
    op.drop_constraint("uq_challenge_completions_user_week", "challenge_completions")
    op.create_unique_constraint(
        "uq_challenge_completions_user_week_direction", "challenge_completions",
        ["user_id", "program_week", "direction_code"])
    op.drop_column("challenge_completions", "challenge_position")
    # Ключ начисления получил направление: без переименования досчёт наград начислил бы второй раз.
    op.execute("""
        UPDATE points_ledger SET event_key = event_key || '\\:nutrition'
        WHERE reason = 'challenge' AND event_key ~ '^pts:challenge:[0-9]+:[0-9]+$'
    """)

    op.drop_table("challenge_selections")
    op.drop_table("mini_challenges")
    op.drop_column("program_weeks", "challenge_position")
    op.execute(sa.text("DELETE FROM bot_texts WHERE key IN :keys").bindparams(
        sa.bindparam("keys", UNUSED_KEYS, expanding=True)))


def downgrade() -> None:
    """Каталог челленджей и тексты вернёт сид прежней версии; прежние выборы не восстанавливаются."""
    op.add_column("program_weeks", sa.Column(
        "challenge_position", sa.SmallInteger(), server_default=sa.text("0"), nullable=False))
    op.alter_column("program_weeks", "challenge_position", server_default=None)
    op.create_table(
        "mini_challenges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("seed_snapshot", postgresql.JSONB()),
        *_timestamps(),
        sa.CheckConstraint("position >= 1", name=op.f("ck_mini_challenges_position_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mini_challenges")),
        sa.UniqueConstraint("key", name=op.f("uq_mini_challenges_key")),
        sa.UniqueConstraint("position", name=op.f("uq_mini_challenges_position")),
    )
    op.create_table(
        "challenge_selections",
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("program_week", sa.SmallInteger(), primary_key=True),
        sa.Column("challenge_position", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("legacy", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    # Прежняя схема знает одну отметку в неделю: остаётся питание, начисления за остальные сохраняются.
    op.execute("""
        DELETE FROM challenge_completions WHERE id NOT IN (
            SELECT DISTINCT ON (user_id, program_week) id FROM challenge_completions
            ORDER BY user_id, program_week, direction_code <> 'nutrition', id)
    """)
    op.execute("""
        UPDATE points_ledger p SET event_key = 'pts:challenge:' || c.user_id || ':' || c.program_week
        FROM challenge_completions c
        WHERE p.event_key = 'pts:challenge:' || c.user_id || ':' || c.program_week || ':' || c.direction_code
    """)
    op.execute("""
        INSERT INTO challenge_selections (user_id, program_week, challenge_position, text, legacy)
        SELECT user_id, program_week, 1, text, true FROM challenge_completions
    """)
    op.add_column("challenge_completions", sa.Column(
        "challenge_position", sa.SmallInteger(), server_default=sa.text("1"), nullable=False))
    op.alter_column("challenge_completions", "challenge_position", server_default=None)
    op.drop_constraint("uq_challenge_completions_user_week_direction", "challenge_completions")
    op.create_unique_constraint(
        "uq_challenge_completions_user_week", "challenge_completions", ["user_id", "program_week"])
    for column in ("direction_code", "level_id", "text", "points"):
        op.drop_column("challenge_completions", column)
    op.drop_table("level_challenges")
