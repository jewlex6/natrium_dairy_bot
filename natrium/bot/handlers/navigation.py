"""Открытие Mini App и перенаправление со старых экранов Telegram."""

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot import keyboards as kb
from natrium.bot.miniapp import LABELS, Page, page_keyboard
from natrium.bot.screens import access_status_text
from natrium.bot.telegram_io import answer_callback
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser, UserProfile
from natrium.services.access import AccessStatus, get_access_status
from natrium.services.users import get_profile

COMMAND_PAGES: dict[str, Page] = {page: page for page in LABELS if page != "home"}
COMMAND_PAGES.update(app="home", help="home")

LEGACY_BUTTONS: dict[str, Page] = {
    kb.BTN_TASKS: "tasks",
    kb.BTN_PATH: "path",
    kb.BTN_STATS: "stats",
    kb.BTN_ACHIEVEMENTS: "achievements",
    kb.BTN_LIBRARY: "library",
    kb.BTN_SETTINGS: "settings",
    kb.BTN_APP: "home",
    kb.BTN_HOW: "home",
}
LEGACY_CALLBACKS: dict[str, Page] = {
    "mt": "tasks",
    "ss": "stats",
    "lib": "library",
    "st": "settings",
    "diary": "home",
    "how": "home",
    "start": "onboarding",
    "onboarding": "onboarding",
    "ob": "onboarding",
    "pc": "tasks",
    "as": "tasks",
}


ALBUM_KEY = "replied_album"


async def repeated_album_item(message: Message, state: FSMContext) -> bool:
    """На альбом бот отвечает один раз. Звать до commit: апдейты ученика сериализует блокировка его строки."""
    group = message.media_group_id
    if group is None:
        return False
    if (await state.get_data()).get(ALBUM_KEY) == group:
        return True
    await state.update_data({ALBUM_KEY: group})
    return False


def check_access_keyboard(settings: Settings, profile: UserProfile | None) -> InlineKeyboardMarkup:
    page: Page = "home" if profile is not None and profile.onboarding_completed_at is not None else "onboarding"
    return page_keyboard(settings.diary_url, page, label="Проверить доступ")


async def entry_screen(
    page: Page, session: AsyncSession, user_id: int, profile: UserProfile | None, status: AccessStatus,
    settings: Settings,
) -> tuple[str, InlineKeyboardMarkup]:
    if not status.is_active:
        return await access_status_text(session, status, settings), check_access_keyboard(settings, profile)
    if profile is None or profile.onboarding_completed_at is None:
        started = profile is not None and bool(profile.onboarding_step)
        label = kb.BTN_RESUME_ONBOARDING if started else "Начать в приложении"
        body = "Настрой программу в приложении «Натриум». Чек-листы и напоминания будут приходить сюда, в чат."
        return body, page_keyboard(settings.diary_url, "onboarding", label=label)
    return "Открой приложение «Натриум».", page_keyboard(settings.diary_url, "home" if page == "onboarding" else page)


async def send_page(
    message: Message, page: Page, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    profile = await get_profile(session, db_user.id)
    status = await get_access_status(session, db_user.id, now=clock.now())
    body, markup = await entry_screen(page, session, db_user.id, profile, status, settings)
    await session.commit()  # соединение с базой не ждёт ответа Telegram
    await message.answer(body, reply_markup=markup)


async def on_command(
    message: Message, command: CommandObject, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    await send_page(message, COMMAND_PAGES[command.command], session, db_user, clock, settings)


async def on_menu_button(
    message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    await send_page(message, LEGACY_BUTTONS[message.text or ""], session, db_user, clock, settings)


async def on_old_button(
    callback: CallbackQuery, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    await session.commit()
    await answer_callback(callback)
    if not isinstance(callback.message, Message):
        return
    data = callback.data or ""
    page = "path" if data in {kb.CB_PATH_HOME, kb.CB_PATH_BASIS} else LEGACY_CALLBACKS[data.partition(":")[0]]
    await send_page(callback.message, page, session, db_user, clock, settings)


async def on_old_input(
    message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    profile = await get_profile(session, db_user.id)
    if profile is None or not (awaiting := profile.awaiting_input):
        raise SkipHandler  # ввода не ждём: ответит общая подсказка
    if profile.onboarding_completed_at is None:
        page = "onboarding"
    elif awaiting.startswith("settings:"):
        page = "settings"
    elif awaiting.startswith("param:"):
        page = "tasks"
    else:
        raise SkipHandler
    await send_page(message, page, session, db_user, clock, settings)


def make_router() -> Router:
    router = Router(name="miniapp_navigation")
    router.message.register(on_command, Command(*COMMAND_PAGES))
    router.message.register(on_menu_button, F.text.in_(LEGACY_BUTTONS))
    router.callback_query.register(
        on_old_button,
        F.data.regexp(r"^(?:mt:|ss:|lib:|st:|diary:|how:|ob:|pc:|as:|start:begin$|onboarding:start$)"),
    )
    router.message.register(on_old_input, F.text, ~F.text.startswith("/"))
    return router
