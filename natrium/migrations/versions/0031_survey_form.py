"""Опрос этапа в базе: вопросы, варианты и настройки; в ответах — тексты, которые видел ученик."""

import html

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

# Заводской опрос: ключ вопроса, текст, варианты (ключ, подпись, предлагать тренера). Ключи стоят в старых кнопках.
QUESTIONS = (
    ("mood", "Как прошёл этап?", (
        ("great", "Отлично", False), ("ok", "Нормально", False), ("hard", "Было тяжело", False),
    )),
    ("hardest", "Что было труднее всего?", (
        ("nutrition", "🥦 Питание", False), ("sleep", "😴 Сон", False), ("activity", "🚶 Активность", False),
        ("time", "⏱ Не хватало времени", False), ("nothing", "Ничего, всё шло легко", False),
    )),
    ("coach", "Нужна ли поддержка тренера?", (
        ("yes", "Да, нужна", True), ("maybe", "Возможно", False), ("no", "Нет", False),
    )),
    ("renew", "Хочешь продолжить программу?", (
        ("yes", "Да, продолжаю", False), ("think", "Пока думаю", False), ("no", "Нет", False),
    )),
)
OLD_KEYS = "key LIKE 'survey.q.%' OR key LIKE 'survey.opt.%'"


def insert_defaults(bind, texts: dict[str, str] | None = None) -> None:
    """Заводской опрос в пустые таблицы. `texts` — изменённые подписи из bot_texts (с HTML-экранированием)."""
    texts = texts or {}

    def label(key: str, default: str) -> str:
        return html.unescape(texts[key]).strip() if texts.get(key, "").strip() else default

    bind.execute(sa.text("INSERT INTO survey_settings (id) VALUES (1)"))
    for position, (key, question, options) in enumerate(QUESTIONS, 1):
        question_id = bind.execute(
            sa.text("INSERT INTO survey_questions (key, text, position) VALUES (:key, :text, :position) RETURNING id"),
            {"key": key, "text": label(f"survey.q.{key}", question), "position": position},
        ).scalar_one()
        for option_position, (option, default, offers_trainer) in enumerate(options, 1):
            bind.execute(
                sa.text(
                    "INSERT INTO survey_options (question_id, key, label, position, offers_trainer) "
                    "VALUES (:question_id, :key, :label, :position, :offers_trainer)"
                ),
                {"question_id": question_id, "key": option, "label": label(f"survey.opt.{key}.{option}", default)[:128],
                 "position": option_position, "offers_trainer": offers_trainer},
            )


def upgrade() -> None:
    now = sa.func.now()
    true, false = sa.text("true"), sa.text("false")
    op.create_table(
        "survey_questions",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=true, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_survey_questions")),
        sa.UniqueConstraint("key", name=op.f("uq_survey_questions_key")),
    )
    op.create_table(
        "survey_options",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("question_id", sa.BigInteger(), nullable=False),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=true, nullable=False),
        sa.Column("offers_trainer", sa.Boolean(), server_default=false, nullable=False),
        sa.ForeignKeyConstraint(["question_id"], ["survey_questions.id"], ondelete="CASCADE",
                                name=op.f("fk_survey_options_question_id_survey_questions")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_survey_options")),
        sa.UniqueConstraint("question_id", "key", name="uq_survey_options_question_key"),
    )
    op.create_table(
        "survey_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=true, nullable=False),
        sa.Column("show_in_app", sa.Boolean(), server_default=false, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_survey_settings_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_survey_settings")),
    )
    op.add_column("survey_answers", sa.Column("question_text", sa.Text()))
    op.add_column("survey_answers", sa.Column("answer_text", sa.Text()))
    bind = op.get_bind()
    insert_defaults(bind, dict(bind.execute(sa.text(f"SELECT key, body FROM bot_texts WHERE {OLD_KEYS}")).all()))
    op.execute(
        "UPDATE survey_answers a SET question_text = q.text, answer_text = o.label "
        "FROM survey_questions q JOIN survey_options o ON o.question_id = q.id "
        "WHERE a.question_key = q.key AND a.answer = o.key"
    )
    op.execute(f"DELETE FROM bot_texts WHERE {OLD_KEYS}")


def downgrade() -> None:
    # Подписи bot_texts вернёт сид прежней версии.
    op.drop_column("survey_answers", "answer_text")
    op.drop_column("survey_answers", "question_text")
    op.drop_table("survey_settings")
    op.drop_table("survey_options")
    op.drop_table("survey_questions")
