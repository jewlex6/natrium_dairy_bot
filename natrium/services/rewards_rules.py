"""Правила наград (этап 04): очки, статусы, вехи серии, достижения. Чистые данные и функции — без БД и Telegram.

Допущение «перерыв»: 3 и более подряд дня без отметок — пропущенные дни (frozen/broken) и дни без чек-листа
(нет доступа, простой после дедлайна). Возвращение — 3 заполненных дня подряд после перерыва.
"""

from dataclasses import dataclass

# Очки за события (brief, «Награды и удержание → Очки и статус»).
POINTS = {
    "daily_done": 10,
    "weekly_done": 20,
    "checklist_filled": 5,
    "perfect_day": 10,
    "week_goal": 30,
    "prep_step": 20,
    "challenge": 50,
    "checkpoint": 100,
    "comeback": 20,
}
REASONS = tuple(POINTS)

# Статусы по сумме очков: (ключ, порог). Названия — bot_texts `status.<ключ>`.
STATUSES: tuple[tuple[str, int], ...] = (
    ("start", 0), ("rhythm", 500), ("confident", 1500), ("lifestyle", 3500), ("legend", 6000),
)
STATUS_KEYS = tuple(k for k, _ in STATUSES)

MILESTONES = (3, 7, 14, 30, 50, 75, 100)
MILESTONE_ACHIEVEMENTS = {7: "streak_7", 30: "streak_30", 100: "streak_100"}

FREEZE_PRICE = 200
MAX_FREEZES = 2
START_FREEZES = 1
BREAK_DAYS = 3  # перерыв: столько дней без отметок подряд
COMEBACK_FILLED_DAYS = 3  # возвращение: столько заполненных дней подряд после перерыва
HONEST_DAYS = 30  # «Честный отчёт»
EXPLORER_CHALLENGES = 4  # «Исследователь»
PERFECT_DAY_MIN_DONE = 3  # идеальный день: не меньше трёх выполненных строк

# Эффект сообщения Telegram 🎉 (праздничные сообщения: веха, статус, чек-поинт).
EFFECT_PARTY = "5046509860389126442"


@dataclass(frozen=True)
class Achievement:
    key: str
    icon: str
    order: int


# Порядок и значки; название и условие — bot_texts `ach.<key>.title` и `ach.<key>.condition`.
ACHIEVEMENTS: tuple[Achievement, ...] = tuple(
    Achievement(key, icon, order)
    for order, (key, icon) in enumerate((
        ("first_step", "👣"), ("streak_7", "🔥"), ("streak_30", "🔥"), ("streak_100", "💯"),
        ("perfect_week", "🌟"),
        ("first_checkpoint_nutrition", "🥦"), ("first_checkpoint_sleep", "😴"), ("first_checkpoint_activity", "🚶"),
        ("mastery_nutrition", "🏅"), ("mastery_sleep", "🏅"), ("mastery_activity", "🏅"),
        ("stage_1", "1️⃣"), ("stage_2", "2️⃣"), ("stage_3", "3️⃣"), ("stage_4", "4️⃣"), ("stage_5", "5️⃣"),
        ("explorer", "🧭"), ("comeback", "🔁"), ("honest", "📝"),
    ), 1)
)
ACHIEVEMENT_KEYS = tuple(a.key for a in ACHIEVEMENTS)
ACHIEVEMENT_BY_KEY = {a.key: a for a in ACHIEVEMENTS}

# Уведомление об уже показанных в итогах достижениях (context): итог дня / недели / сообщение вехи.
SHOWN_CONTEXT_PREFIXES = ("checklist:", "week:", "milestone:")


def status_for_points(points: int) -> str:
    key = STATUSES[0][0]
    for status, threshold in STATUSES:
        if points >= threshold:
            key = status
    return key


def next_status(points: int) -> tuple[str, int] | None:
    """Следующий статус и порог очков, None — достигнут последний."""
    for status, threshold in STATUSES:
        if points < threshold:
            return status, threshold
    return None


def days_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "дня"
    return "дней"


def weeks_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "неделя"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "недели"
    return "недель"
