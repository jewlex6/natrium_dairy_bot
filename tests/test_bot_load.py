"""Нагрузка на бота: одновременные нажатия, порядок перерисовок, пауза по просьбе Telegram."""

import asyncio
from contextlib import suppress
from datetime import date

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetMe, GetUpdates, SendMessage
from aiogram.types import User
from pydantic import SecretStr
from sqlalchemy import event, func, select

from natrium.bot import checklist_message
from natrium.bot import main as bot_main
from natrium.bot.checklist_message import build_message
from natrium.models import ChecklistLine
from natrium.services.schedule import MORNING
from tests.factories import create_user, msk
from tests.telegram import RecordingSession, callback_update, make_bot, retry_after, tg_user

START = date(2026, 11, 30)
SLOT = msk(2026, 12, 1, 8, 30)


async def _issued(world, telegram_id=777):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, telegram_id=telegram_id, mode=MORNING, start_date=START)
    await world.tick(SLOT)
    cl = await world.checklist(uid, START)
    return cl, [line.id for line in await world.lines(cl.id)]


async def _assert_chat_matches_db(world, cl):
    async with world.session_factory() as s:
        text, markup = await build_message(s, cl.id, now=world.clock.now())
    shown = next(m for m in world.rec.screen() if m.id == cl.message_id)
    assert (shown.text, shown.reply_markup) == (text, markup)


async def _redraws_done():
    async with asyncio.timeout(10):
        while checklist_message._tasks:
            await asyncio.gather(*checklist_message._tasks)


# --- много нажатий сразу ---------------------------------------------------------------------------

class SlowTelegram(RecordingSession):
    """Каждый запрос идёт delay секунд; накопленные апдейты приходят одной пачкой, как после простоя бота."""

    def __init__(self, updates, delay):
        super().__init__()
        self.updates, self.delay = updates, delay
        self.active = self.peak = 0

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetMe):
            return User(id=123456, is_bot=True, first_name="Натриум", username="natrium_test_bot")
        if isinstance(method, GetUpdates):
            batch, self.updates = self.updates, []
            await asyncio.sleep(0 if batch else 0.05)
            return batch
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            return await super().make_request(bot, method, timeout)
        finally:
            self.active -= 1


async def test_forty_marks_at_once_are_all_saved_and_answered(world, settings, monkeypatch, tmp_path):
    """Настоящий процесс бота: его пул соединений, предел апдейтов и polling."""
    world.clock.set(msk(2026, 11, 30, 9, 0))
    ids = [await create_user(world, telegram_id=1000 + i, mode=MORNING, start_date=START) for i in range(40)]
    await world.tick(SLOT)
    updates = []
    for i, uid in enumerate(ids):
        cl = await world.checklist(uid, START)
        line = (await world.lines(cl.id))[0]
        updates.append(callback_update(f"cl:{line.id}:d", tg_user(1000 + i), cl.message_id))
    bot, _ = make_bot()
    bot.session = telegram = SlowTelegram(updates, delay=0.2)
    monkeypatch.setenv("NATRIUM_HEARTBEAT_DIR", str(tmp_path / "heartbeat"))
    monkeypatch.setattr(bot_main, "get_settings", lambda: settings.model_copy(
        update={"bot_token": SecretStr("123456:TEST-token")}))
    monkeypatch.setattr(bot_main, "make_bot", lambda _settings: bot)
    monkeypatch.setattr(bot_main, "SystemClock", lambda: world.clock)
    engines, make_engine = [], bot_main.make_engine
    monkeypatch.setattr(bot_main, "make_engine", lambda *a, **kw: engines.append(make_engine(*a, **kw)) or engines[0])

    service = asyncio.create_task(bot_main.main())
    try:
        async with asyncio.timeout(20):  # ожидание свободного соединения длится 30 секунд
            while len(telegram.sent(EditMessageText)) < 40:
                assert not service.done(), service.exception()
                await asyncio.sleep(0.05)
    finally:
        service.cancel()
        with suppress(asyncio.CancelledError):
            await service

    async with world.session_factory() as s:
        saved = await s.scalar(select(func.count()).select_from(ChecklistLine).where(ChecklistLine.answer == "done"))
    assert saved == 40
    assert len(telegram.sent(AnswerCallbackQuery)) == 40
    # Обработчику может понадобиться второе соединение, ещё пять — блокировке poller и фоновым задачам.
    assert engines[0].pool.size() >= bot_main.UPDATE_LIMIT * 2 + 5
    assert telegram.peak <= bot_main.UPDATE_LIMIT + 1  # ещё один запрос может идти от планировщика


async def test_database_connection_is_free_during_telegram_calls(world, engine):
    cl, lines = await _issued(world)
    busy, offenders = set(), []
    event.listen(engine.sync_engine, "checkout", lambda _dbapi, record, _proxy: busy.add(id(record)))
    event.listen(engine.sync_engine, "checkin", lambda _dbapi, record: busy.discard(id(record)))
    real = world.rec.make_request

    async def watched(bot, method, timeout=None):
        if busy:
            offenders.append(method)
        return await real(bot, method, timeout)

    world.rec.make_request = watched
    for line in lines:
        await world.press(f"cl:{line}:d", message_id=cl.message_id)
    await world.press(f"cl:{lines[0]}:d", message_id=cl.message_id)  # «уже отмечено»
    for command in ("/start", "/checklist", "/app", "/diary", "/food", "/food овсянка"):
        await world.command(command)
    for data in (f"cl:open:{cl.id}", "mc:1", "mc:1:sleep", "mt:1", "fj:d:2026-12-01", "fj:l:2026-12-01", "fj:old"):
        await world.press(data, message_id=cl.message_id)
    assert any("Итог дня" in m.text for m in world.sends())
    assert len(world.rec.calls) > 20
    assert offenders == []


# --- вид чек-листа в чате --------------------------------------------------------------------------

async def test_late_edit_does_not_bring_back_old_checklist(world, monkeypatch):
    """Ответ на первую правку приходит позже второй отметки: в чате всё равно остаётся последнее состояние."""
    cl, (first, second, _) = await _issued(world)
    real, started = checklist_message.edit_text, asyncio.Event()

    async def slow_first_edit(*args):
        if not started.is_set():
            started.set()
            await asyncio.sleep(0.3)
        return await real(*args)

    monkeypatch.setattr(checklist_message, "edit_text", slow_first_edit)
    slow = asyncio.create_task(world.press(f"cl:{first}:d", message_id=cl.message_id))
    async with asyncio.timeout(10):
        await started.wait()
    await world.press(f"cl:{second}:d", message_id=cl.message_id)
    await slow
    await _assert_chat_matches_db(world, cl)
    assert len(world.rec.sent(EditMessageText)) == 2


async def test_redraw_repeats_after_rate_limit(world):
    cl, (first, second, _) = await _issued(world)
    world.rec.fail_next(EditMessageText, retry_after(1))
    world.rec.fail_next(EditMessageText, retry_after(0))
    await world.press(f"cl:{first}:d", message_id=cl.message_id)
    await world.press(f"cl:{second}:d", message_id=cl.message_id)
    assert len(world.rec.sent(EditMessageText)) == 1  # пока действует пауза, новых правок нет
    assert len(world.rec.sent(AnswerCallbackQuery)) == 2  # на нажатия бот отвечает сразу
    await _redraws_done()
    assert len(world.rec.sent(EditMessageText)) == 3
    await _assert_chat_matches_db(world, cl)


async def test_closed_checklist_loses_buttons_after_rate_limit(world):
    cl, _ = await _issued(world)
    world.rec.fail_next(EditMessageText, retry_after(0))
    await world.tick(cl.deadline_at)
    await _redraws_done()
    await _assert_chat_matches_db(world, cl)


async def test_stop_cancels_waiting_redraws(world):
    cl, lines = await _issued(world)
    world.rec.fail_next(EditMessageText, retry_after(600))
    await world.press(f"cl:{lines[0]}:d", message_id=cl.message_id)
    assert checklist_message._tasks
    await checklist_message.stop_redraws()
    assert not checklist_message._delayed and not checklist_message._editing
    assert len(world.rec.sent(EditMessageText)) == 1


# --- ответ на нажатие ------------------------------------------------------------------------------

@pytest.mark.parametrize("too_late", [False, True])
async def test_button_is_answered_first_and_late_answer_keeps_the_rest(world, too_late):
    cl, lines = await _issued(world)
    for line in lines[:-1]:
        await world.press(f"cl:{line}:d", message_id=cl.message_id)
    world.rec.calls.clear()
    if too_late:
        world.rec.fail_next(AnswerCallbackQuery, TelegramBadRequest(
            method=AnswerCallbackQuery(callback_query_id="1"), message="query is too old"))
    await world.press(f"cl:{lines[-1]}:d", message_id=cl.message_id)
    kinds = [type(call) for call in world.rec.calls]
    assert kinds[:3] == [AnswerCallbackQuery, EditMessageText, SendMessage]
    assert "Итог дня" in world.sends()[0].text
    assert (await world.checklist(cl.user_id, START)).summary_state == "sent"
    await _assert_chat_matches_db(world, cl)


async def test_failed_redraw_does_not_lose_day_summary(world, monkeypatch):
    """Итог дня захвачен вместе с отметкой: если перерисовка сорвалась, он всё равно должен уйти."""
    cl, lines = await _issued(world)
    for line in lines[:-1]:
        await world.press(f"cl:{line}:d", message_id=cl.message_id)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("сбой базы")

    monkeypatch.setattr(checklist_message, "build_message", broken)
    await world.press(f"cl:{lines[-1]}:d", message_id=cl.message_id)
    assert any("Итог дня" in m.text for m in world.sends())
    assert (await world.checklist(cl.user_id, START)).summary_state == "sent"
    assert not checklist_message._editing
