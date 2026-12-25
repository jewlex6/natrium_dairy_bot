from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, WebAppInfo

from natrium.seed.texts_data import HOW_IT_WORKS_SCREENS

CB_BEGIN = "start:begin"
CB_HOW = "how:"  # how:<номер экрана>
CB_ONBOARDING_START = "onboarding:start"

BTN_APP = "Открыть Натриум"
BTN_CHECKLIST = "📋 Чек-лист"
BTN_TASKS = "🎯 Мои задания"
BTN_PATH = "🗺 Путь"
BTN_STATS = "📊 Статистика"
BTN_ACHIEVEMENTS = "🏆 Достижения"
BTN_LIBRARY = "📚 Библиотека"
BTN_SETTINGS = "⚙️ Настройки"
BTN_HOW = "❓ Как работает бот"
BTN_DIARY = "🍽 Дневник питания"
BTN_CHALLENGES = "🎯 Мини-челленджи"

# Callback-и экранов меню (этап 04, фаза B)
CB_TASKS_HOME = "mt:home"  # «Мои задания»: главный экран и «← Назад» из карточек
CB_TASKS = "mt:"  # mt:why:<a> | mt:tips:<a> | mt:deep:<a>
CB_TASKS_PREP = "mt:preps"
CB_TASKS_PREP_DONE = "mt:prep_done:"
CB_STATS = "ss:"  # ss:home | ss:cal:YYYY-MM
CB_STATS_BASIS = "ss:basis"
CB_PATH_BASIS = "ss:basis:path"
CB_PATH_HOME = "ss:path"
CB_LIBRARY = "lib:"  # lib:home | lib:t:<тема>[:<страница>] | lib:i:<материал> | lib:l:<назначение>[:<роль>]
CB_GOALS = "st:goals"


def main_menu() -> ReplyKeyboardMarkup:
    """Главное меню активного пользователя."""
    rows = [
        (BTN_CHECKLIST, BTN_TASKS), (BTN_PATH, BTN_STATS), (BTN_ACHIEVEMENTS, BTN_LIBRARY), (BTN_SETTINGS, BTN_HOW),
        (BTN_DIARY,),
    ]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows], resize_keyboard=True,
    )


def habit_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_CHECKLIST), KeyboardButton(text=BTN_CHALLENGES)],
            [KeyboardButton(text=BTN_DIARY), KeyboardButton(text=BTN_APP)],
        ],
        resize_keyboard=True,
    )


BTN_RESUME_ONBOARDING = "Продолжить в приложении"


def start_keyboard(*, resume: bool = False) -> InlineKeyboardMarkup:
    """resume — настройка уже начата: «Начать» становится «Продолжить настройку»."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=BTN_RESUME_ONBOARDING if resume else "Начать", callback_data=CB_BEGIN)],
        [InlineKeyboardButton(text="Как работает бот", callback_data=f"{CB_HOW}1")],
    ])


HOW_SETUP_NEW, HOW_SETUP_RESUME, HOW_SETUP_DONE = "new", "resume", "done"


def how_keyboard(screen: int, *, setup: str = HOW_SETUP_NEW) -> InlineKeyboardMarkup | None:
    """Кнопки справки. setup — состояние настройки: new → «К настройке», resume → «Продолжить настройку»,
    done → кнопки настройки нет (на последнем экране клавиатуры нет совсем)."""
    row = []
    if screen < HOW_IT_WORKS_SCREENS:
        row.append(InlineKeyboardButton(text="Дальше", callback_data=f"{CB_HOW}{screen + 1}"))
    if setup != HOW_SETUP_DONE:
        label = BTN_RESUME_ONBOARDING if setup == HOW_SETUP_RESUME else "К настройке"
        row.append(InlineKeyboardButton(text=label, callback_data=CB_BEGIN))
    return InlineKeyboardMarkup(inline_keyboard=[row]) if row else None


def no_access_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Как работает бот", callback_data=f"{CB_HOW}1")],
    ])


def onboarding_entry_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Настроить", callback_data=CB_ONBOARDING_START)],
    ])


CB_TZ_ONBOARDING = "ob:tz:"
CB_TZ_SETTINGS = "st:tz:"


def _timezone_auto_row(url: str | None) -> list[list[InlineKeyboardButton]]:
    if not url:
        return []
    return [[InlineKeyboardButton(text="Определить автоматически", web_app=WebAppInfo(url=url))]]


def tz_confirm_keyboard(auto_url: str | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=_timezone_auto_row(auto_url) + [[
        InlineKeyboardButton(text="Оставить", callback_data=f"{CB_TZ_ONBOARDING}keep"),
        InlineKeyboardButton(text="Изменить", callback_data=f"{CB_TZ_ONBOARDING}change"),
    ]])


def timezone_keyboard(
    prefix: str, auto_url: str | None = None, request: str | None = None,
) -> InlineKeyboardMarkup:
    """Список поясов; prefix — ob:tz: (онбординг) или st:tz: (настройки). Кнопки: <prefix>pick:<idx>, <prefix>other."""
    from natrium.services.timezones import TIMEZONES

    suffix = f":{request}" if request else ""
    buttons = [
        InlineKeyboardButton(text=city, callback_data=f"{prefix}pick:{i}{suffix}")
        for i, (city, _) in enumerate(TIMEZONES)
    ]
    rows = _timezone_auto_row(auto_url)
    rows.extend(buttons[i:i + 2] for i in range(0, len(buttons), 2))
    rows.append([InlineKeyboardButton(text="Другой", callback_data=f"{prefix}other{suffix}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mode_keyboard(prefix: str) -> InlineKeyboardMarkup:
    """prefix — ob:mode: или st:mode:; значения morning / evening."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Утром за вчера (рекомендуем)", callback_data=f"{prefix}morning")],
        [InlineKeyboardButton(text="Вечером за сегодня", callback_data=f"{prefix}evening")],
    ])


def skip_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Пропустить", callback_data="ob:skip")]])


def settings_keyboard(reminders_enabled: bool) -> InlineKeyboardMarkup:
    toggle = "Напоминания: вкл" if reminders_enabled else "Напоминания: выкл"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Режим", callback_data="st:mode"),
         InlineKeyboardButton(text="Время", callback_data="st:time")],
        [InlineKeyboardButton(text="Часовой пояс", callback_data="st:tz")],
        [InlineKeyboardButton(text=toggle, callback_data="st:rem")],
        [InlineKeyboardButton(text="🎯 Мои цели", callback_data=CB_GOALS)],
    ])
