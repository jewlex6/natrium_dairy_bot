"""Карта «какой текст на каком экране»: по ней строится редактор текстов в админке.

Каждый ключ сида (BOT_TEXTS вместе с подписями Mini App) лежит ровно в одном разделе — это проверяет тест.
Тексты, которые видны и в чате, и в Mini App, перечислены в разделах Mini App и отмечены в BOTH.
Порядок ключей — порядок в сиде, то есть примерно порядок появления на экране.
"""

from dataclasses import dataclass

from natrium.seed.app_texts import PLACEHOLDERS  # noqa: F401 — редактор берёт подсказки по подстановкам отсюда
from natrium.seed.texts_data import BOT_TEXTS

# Экраны ошибок и ожидания, которые Mini App рисует без ответа сервера (поле `state` сообщения предпросмотру).
STATES = ("loading", "telegram", "session", "access", "network", "screen")


@dataclass(frozen=True)
class View:
    """Что показать в телефоне: поля PreviewView (screen_preview) и/или состояние без ответа сервера."""

    id: str
    title: str
    page: str = "home"
    target: str | None = None
    student: str = "active"  # "active" или "new:<шаг>"
    state: str | None = None
    nav: str | None = None  # показать в кадре меню приложения: "bar", "more" (раскрыто «Ещё») или "back"


@dataclass(frozen=True)
class Section:
    id: str
    group: str  # app | chat | trainer
    title: str
    hint: str
    keys: tuple[str, ...]
    views: tuple[View, ...] = ()


_SEED_KEYS = tuple(entry["key"] for entry in BOT_TEXTS)


def _keys(*patterns: str, skip: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Ключи сида по образцам в порядке образцов: «a.b.» или «a.b_» — начало ключа, иначе ключ целиком."""
    found: dict[str, None] = {}
    for pattern in patterns:
        matched = [k for k in _SEED_KEYS if (k.startswith(pattern) if pattern[-1] in "._" else k == pattern)]
        if not matched:
            raise LookupError(f"Нет текстов по образцу {pattern}")
        found.update(dict.fromkeys(k for k in matched if k not in skip))
    return tuple(found)


# Показываются и в чате, и в Mini App: в редакторе лежат там, где их видно в приложении.
BOTH = frozenset(_keys("status.", "ach.", "stats.legend"))

# Пометки у поля: в телефоне такого текста не увидеть, сколько ни печатай.
AFTER_ACTION = frozenset(_keys(
    "app.common.save", "app.common.refresh", "app.common.close",
    "app.home.send_requested", "app.home.send_notice", "app.home.challenge_done", "app.home.challenge_notice",
    "app.task.prep_notice",
    "app.setup.ready", "app.setup.days_label", "app.setup.times_label", "app.setup.week_target",
    "app.setup.choose_level_goal", "app.setup.days_exact_short", "app.setup.days_min_short", "app.setup.all_days",
    "app.setup.confirm_days", "app.setup.continue", "app.setup.skip", "app.setup.finish", "app.setup.applied_now",
    "app.setup.applied_week", "app.setup.times",
    "app.stats.freeze_",  # окно покупки заморозки
    "app.diary.photo_",
    "app.settings.detect_zone", "app.settings.saved_", "app.settings.goal_long", "app.settings.goal_short",
    "app.settings.next", "app.settings.zone_detected", "app.settings.zone_default", "app.settings.zone_chosen",
    "app.settings.zone_phone", "app.settings.zone_unknown", "app.settings.zone_manual", "app.settings.zone_choose",
    "app.settings.zone_other", "app.settings.zone_default_mark", "app.settings.zone_search",
    "app.settings.goal_add", "app.settings.goal_edit", "app.settings.chip_",
    "app.onboarding.completed",
    "app.state.section", "app.state.refresh_failed", "app.state.check_result", "app.state.fallback_",
    "app.state.bad_answer", "app.state.no_connection", "app.error.",
))
# Зависят от состояния ученика, которого нет у образца.
NOT_IN_SAMPLE = frozenset(_keys(
    "app.common.empty_section", "app.common.new", "app.common.choose_option",
    "app.home.stamp_not_today", "app.home.stamp_postponed", "app.home.stamp_failed", "app.home.stamp_missed",
    "app.home.stage_done", "app.home.next_none", "app.home.send_now",
    "app.home.send_used", "app.home.send_closes", "app.home.now",
    "app.tasks.empty", "app.tasks.scheduled", "app.tasks.rule_title", "app.tasks.rule_text", "app.tasks.workout_marks",
    "app.task.study", "app.task.open_link", "app.task.not_ready_post", "app.task.not_ready_video",
    "app.task.chip_window", "app.task.chip_night", "app.task.chip_plan_b", "app.task.chip_fast",
    "app.task.chip_composition", "app.task.link_needed", "app.task.kind_", "app.task.material_level",
    "app.setup.already", "app.setup.starts_week", "app.setup.main_variant", "app.setup.other_variant",
    "app.setup.choose",
    "app.path.state_current", "app.path.state_pending", "app.path.state_scheduled", "app.path.rope_done",
    "app.stats.prev_month", "app.stats.next_month",
    "status.confident", "status.lifestyle", "status.legend", "ach.first_step.condition", "ach.streak_7.condition",
    "app.library.filter_video", "app.library.filter_template", "app.library.hint_full",
    "app.library.prev_page", "app.library.next_page", "app.library.level_empty",
    "app.library.choose_level", "app.library.level_done",
    "app.diary.locked", "app.diary.locked_lead", "app.diary.open_path", "app.diary.why_", "app.diary.benefit",
    "app.diary.yesterday", "app.diary.empty_", "app.diary.count_none", "app.diary.unlock_level",
    "app.diary.current_level", "app.diary.unset_hint",
    "app.settings.mode_morning", "app.settings.mode_evening", "app.settings.reminders_off",
    "app.settings.reminders_off_short", "app.settings.goal_tap",
    "app.onboarding.step_done", "app.onboarding.plan_evening",
))

_FOR_STUDENT_FROM_TRAINER = ("trainer.survey_contact",)
_STEP_TITLES = (
    ("timezone", "Часовой пояс"), ("mode", "Утром или вечером"), ("time", "Время чек-листа"),
    ("goal_long", "Цель на год"), ("goal_short", "Ближайшая цель"), ("tasks", "Первые задания"),
    ("prep", "Подготовительный шаг"), ("done", "Готово"),
)

SECTIONS: tuple[Section, ...] = (
    Section("menu", "app", "Меню и общее", "Нижнее меню и кнопки, которые повторяются на разных экранах.",
            _keys("app.nav.", "app.common."),
            (View("home", "Нижнее меню", nav="bar"), View("more", "Кнопка «Ещё»", nav="more"),
             View("task", "Внутри раздела", "tasks", "@task", nav="back"),
             View("path", "Путь", "path", nav="bar"), View("diary", "Дневник", "diary", nav="bar"))),
    Section("home", "app", "Главная", "Первый экран Mini App.",
            _keys("app.home."), (View("home", "Главная"),)),
    Section("tasks", "app", "Мои задания", "Список заданий на неделю.",
            _keys("app.tasks."), (View("tasks", "Мои задания", "tasks"),)),
    Section("task", "app", "Экран задания", "Открывается по кнопке «О задании».",
            _keys("app.task."), (View("task", "Задание", "tasks", "@task"),)),
    Section("setup", "app", "Настройка задания", "Выбор дней, частоты и параметров нового задания.",
            _keys("app.setup."), (View("setup", "Настройка", "tasks", "@setup"),)),
    Section("path", "app", "Путь", "Лестницы уровней по трём направлениям.",
            _keys("app.path."), (View("path", "Путь", "path"), View("ladder", "Уровни питания", "path", "@path"))),
    Section("stats", "app", "Статистика", "Очки, серия, заморозки и календарь.",
            _keys("app.stats.", "stats.legend"),
            (View("stats", "Статистика", "stats"), View("month", "Календарь", "stats", "@month"))),
    Section("achievements", "app", "Достижения", "Медали и статус по очкам.",
            _keys("app.ach.", "status.", "ach."), (View("achievements", "Достижения", "achievements"),)),
    Section("library", "app", "Библиотека", "Материалы по темам и уровням.",
            _keys("app.library."),
            (View("library", "Библиотека", "library"), View("topic", "Полка питания", "library", "@topic"),
             View("sleep", "Сон", "library", "sleep:0"), View("activity", "Активность", "library", "activity:0"),
             View("habits", "Привычки", "library", "habits:0"))),
    Section("diary", "app", "Дневник питания", "Фото и записи о еде по дням.",
            _keys("app.diary."), (View("diary", "Дневник", "diary"),)),
    Section("settings", "app", "Настройки", "Расписание чек-листа, пояс, напоминания и цели.",
            _keys("app.settings."), (View("settings", "Настройки", "settings"),)),
    Section("onboarding", "app", "Первый запуск", "Шаги настройки при первом входе.",
            _keys("app.onboarding."),
            tuple(View(step, title, "onboarding", student=f"new:{step}") for step, title in _STEP_TITLES)),
    # Карточке опроса нужен сам опрос на ученике-образце: это аргумент arrange у preview_screens.
    Section("survey", "app", "Опрос", "Карточка опроса после этапа на главной.",
            _keys("app.survey."), (View("survey", "Вопрос"), View("survey_done", "Итог"))),
    Section("errors", "app", "Ошибки и паузы", "Нет сети, сессия истекла, доступ на паузе и сообщения об ошибках.",
            _keys("app.state.", "app.error."),
            tuple(View(state, title, state=state) for state, title in zip(STATES, (
                "Загрузка", "Вне Telegram", "Сессия истекла", "Доступ на паузе", "Нет сети", "Экран не открылся",
            ), strict=True))),

    Section("access", "chat", "Доступ", "Ответы и сообщения бота о том, открыт ли доступ.", _keys("access.")),
    Section("fallback", "chat", "Непонятное сообщение", "Ответ на текст, стикер или голосовое вне команд.",
            _keys("bot.")),
    Section("checklist", "chat", "Чек-лист", "Ежедневный чек-лист и напоминание о нём.", _keys("checklist.")),
    Section("rewards", "chat", "Награды и статусы", "Очки, серия и достижения в сообщениях бота.",
            _keys("rewards.")),
    Section("week", "chat", "Итоги недели", "Сообщение после закрытой недели.",
            _keys("progress.week.", skip=("progress.week.stage",))),
    Section("challenges", "chat", "Мини-челленджи", "Список челленджей недели, отметка и строка счёта.",
            _keys("challenges.", "progress.cb_challenge_done", "progress.cb_challenge_unavailable",
                  "progress.cb_challenge_already")),
    Section("offers", "chat", "Предложения и решения", "Бот предлагает изменить цель и принимает ответ.",
            _keys("progress.offer.", "progress.opt.", "progress.when.", "progress.settled.", "progress.tips",
                  "progress.tips.", "progress.cb_expired", "progress.cb_already")),
    Section("checkpoint", "chat", "Чек-поинты и привычки", "Закреплённое задание, новое задание и проверка привычек.",
            _keys("progress.checkpoint", "progress.checkpoint_goal", "progress.direction_done",
                  "progress.program_done", "progress.btn.setup", "progress.pending_setup", "progress.habits.",
                  "progress.btn.habit_y", "progress.btn.habit_s", "progress.btn.habit_n")),
    Section("stage", "chat", "Итоги этапа и картинка", "Сообщение и картинка в конце этапа.",
            _keys("progress.week.stage", "progress.stage.", "stage.")),
    Section("survey_chat", "chat", "Опрос после этапа", "Вопросы и благодарность в чате.",
            _keys("survey.", "trainer.survey_contact")),
    Section("content", "chat", "Материалы", "Карточки «Зачем», «Как» и «Глубже».", _keys("content.")),

    Section("trainer", "trainer", "Сообщения тренеру", "Список учеников и уведомления тренеру.",
            _keys("trainer.", skip=_FOR_STUDENT_FROM_TRAINER)),
)
