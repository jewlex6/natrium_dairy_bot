"""Экран тренера и доставка накопленных ему уведомлений. Стоит сразу после delete_data, до start."""

from aiogram import Bot, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.handlers.navigation import repeated_album_item
from natrium.bot.handlers.start import cmd_start
from natrium.bot.text_limits import utf16_len
from natrium.bot.trainer_sender import flush_notifications
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser, Trainer
from natrium.services.access import get_access_status
from natrium.services.progression_rules import stage_of, stage_title
from natrium.services.stats import display_week
from natrium.services.texts import load_texts, render

MAX_LINES = 30
MAX_LENGTH = 4096  # единиц UTF-16
RESERVE = 200  # место под «ещё N»


async def trainer_screen(session: AsyncSession, trainer_id: int) -> str:
    texts = await load_texts(session, ["trainer.screen", "trainer.student_line", "trainer.more"])
    own = TelegramUser.trainer_id == trainer_id
    count = await session.scalar(select(func.count()).select_from(TelegramUser).where(own))
    students = (await session.scalars(
        select(TelegramUser).where(own).order_by(TelegramUser.first_name, TelegramUser.id).limit(MAX_LINES)
    )).all()
    room = MAX_LENGTH - RESERVE - utf16_len(render(texts["trainer.screen"], count=count, students=""))
    lines: list[str] = []
    for student in students:
        week = await display_week(session, student.id)
        stage = min(stage_of(week), 5)
        line = render(
            texts["trainer.student_line"], name=student.display_name,
            username=f" (@{student.username})" if student.username and student.first_name else "",
            stage=stage, stage_name=stage_title(stage), week=week,
        )
        if utf16_len(line) + 1 > room:
            break
        room -= utf16_len(line) + 1
        lines.append(line)
    if count > len(lines):
        lines.append(render(texts["trainer.more"], count=count - len(lines)))
    return render(texts["trainer.screen"], count=count, raw={"students": "\n".join(lines)})


async def is_trainer(message: Message, trainer: Trainer | None = None) -> bool:
    return trainer is not None


async def on_trainer_message(
    message: Message, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, trainer: Trainer, clock: Clock, settings: Settings, state: FSMContext,
) -> None:
    words = (message.text or "").split(maxsplit=1)
    start = bool(words) and words[0].partition("@")[0] == "/start"
    active = (await get_access_status(session, db_user.id, now=clock.now())).is_active
    trainer_id = trainer.id
    if start or (not active and not await repeated_album_item(message, state)):
        body = await trainer_screen(session, trainer_id)
        await session.commit()  # изменения тренера зафиксированы до вызова Telegram
        await message.answer(body)
        if active:
            await cmd_start(message, session, db_user, clock, settings)
    await session.commit()
    await flush_notifications(bot, session_factory, clock, trainer_id=trainer_id)
    if active and not start:
        raise SkipHandler  # тренер с доступом пользуется остальными командами как ученик


def make_router() -> Router:
    router = Router(name="trainer")
    router.message.register(on_trainer_message, is_trainer)
    return router
