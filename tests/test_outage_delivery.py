"""Сбой бота или Telegram: что не ушло, повторяется; ночь, порядок сообщений и защита прохода."""

import asyncio
from datetime import date, time, timedelta

import aiohttp
import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText, SendMessage
from sqlalchemy import update

from natrium.bot.outbox_sender import flush_user_outbox
from natrium.bot.telegram_io import classify, send_text
from natrium.models import BotOutbox, Checklist, ServiceOutage, TelegramUser, TrainerNotification
from natrium.services.checklists import open_checklists
from natrium.services.demo.next_day import release_demo_outbox
from natrium.services.progression_outbox import enqueue_message
from natrium.services.schedule import EVENING
from tests.factories import create_user, db_all, msk, outbox_of
from tests.telegram import (
    forbidden, net_error, not_sent_error, retry_after, server_error,
)
from tests.test_trainers import admin_id, assign, confirm, queue, write

START = date(2026, 11, 30)
SLOT = msk(2026, 12, 1, 8, 30)  # утренний чек-лист за 30 ноября, дедлайн 2 декабря 00:00
VEG = {"nutrition.vegetables": {}}
MINUTE = timedelta(minutes=1)


async def _user(world, **kw):
    world.clock.set(msk(2026, 12, 1, 7, 0))
    kw.setdefault("start_date", START)
    kw.setdefault("levels", VEG)
    return await create_user(world, **kw)


async def _evening(world, at=time(21, 0)):
    """Вечерний чек-лист за 1 декабря: слот 1-го, дедлайн 2-го в 12:00."""
    return await _user(world, mode=EVENING, checklist_time=at, start_date=date(2026, 12, 1))


async def _only(world, uid) -> Checklist:
    (cl,) = await world.checklists(uid)
    return cl


def _down(world, error=not_sent_error, method=SendMessage, times=500):
    for _ in range(times):
        world.rec.fail_next(method, error())


def _up(world):
    world.rec._failures.clear()


async def _outage(world, started, ended=None):
    async with world.session_factory() as s:
        s.add(ServiceOutage(started_at=started, ended_at=ended, reason="bot"))
        await s.commit()


async def _queue(world, uid, kind="week_summary", ref="x", body="итог", not_before=None):
    async with world.session_factory() as s:
        outbox_id = await enqueue_message(
            s, user_id=uid, kind=kind, ref_key=ref, body=body, not_before=not_before or world.clock.now())
        await s.commit()
    return outbox_id


async def _row(world, ref="x") -> BotOutbox:
    (row,) = await db_all(world, BotOutbox, BotOutbox.ref_key == ref)
    return row


def _bodies(world):
    return [m.text for m in world.rec.sent(SendMessage)]


def _delivered(world):
    return [m.text for m in world.rec.timeline]


async def _outbox_step(world, at):
    world.clock.set(at)
    await world.scheduler.tick()


# --- классификация ------------------------------------------------------------------------------------


def _network(original):
    error = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="x")
    if original is not None:
        error.original = original.__new__(original)
    return error


@pytest.mark.parametrize("original", [
    aiohttp.ClientConnectorError, aiohttp.ClientConnectorDNSError, aiohttp.ClientConnectorSSLError,
    aiohttp.ClientConnectorCertificateError, aiohttp.ClientProxyConnectionError,
])
def test_connect_failures_are_not_sent(original):
    assert classify(_network(original)).kind == "not_sent"


@pytest.mark.parametrize("exc", [
    _network(None), _network(aiohttp.ServerDisconnectedError), _network(aiohttp.ConnectionTimeoutError),
    _network(TimeoutError), _network(aiohttp.ClientOSError), server_error(), TimeoutError(), RuntimeError("x"),
])
def test_unknown_results_are_uncertain(exc):
    assert classify(exc).kind == "uncertain"


def test_api_answers_keep_their_kinds():
    bad = TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message="x")
    assert [classify(e).kind for e in (retry_after(3), forbidden(), bad)] == ["retry_after", "failed", "failed"]


async def test_real_refused_connection_is_not_sent():
    session = AiohttpSession(api=TelegramAPIServer.from_base("http://127.0.0.1:1"))
    async with Bot("123456:TEST-token", session=session) as bot:
        assert (await send_text(bot, 1, "x")).kind == "not_sent"


# --- чек-лист -----------------------------------------------------------------------------------------


async def test_not_sent_does_not_spend_attempt(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(SLOT)
    cl = await _only(world, uid)
    assert (cl.delivery_state, cl.delivery_attempts, cl.next_attempt_at) == ("pending", 0, SLOT + MINUTE)


@pytest.mark.parametrize("minutes", [5, 180])
async def test_delivered_once_after_outage(world, minutes):
    uid = await _user(world)
    _down(world)
    for step in range(minutes * 2):
        await world.tick(SLOT + timedelta(seconds=30 * step))
    assert world.rec.timeline == []
    _up(world)
    for step in range(1, 20):
        await world.tick(SLOT + timedelta(minutes=minutes, seconds=30 * step))
    assert len([t for t in _delivered(world) if "Чек-лист за" in t]) == 1
    cl = await _only(world, uid)
    assert (cl.delivery_state, cl.delivery_attempts) == ("sent", 1)


async def test_uncertain_pause_grows_without_attempt_limit(world):
    uid = await _user(world)
    _down(world, net_error)
    now, pauses = SLOT, []
    for _ in range(8):
        await world.tick(now)
        cl = await _only(world, uid)
        pauses.append((cl.next_attempt_at - now) / MINUTE)
        await world.tick(cl.next_attempt_at - timedelta(seconds=1))  # пауза не прошла
        now = cl.next_attempt_at
    assert pauses == [1, 2, 4, 8, 16, 30, 30, 30]
    assert len(_bodies(world)) == 8


async def test_manual_reopen_cancels_retry(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(SLOT)
    await world.command("/checklist")
    assert (await _only(world, uid)).delivery_state == "sent"
    before = len(_bodies(world))
    await world.tick(SLOT + 10 * MINUTE)
    assert len(_bodies(world)) == before


async def test_reminder_is_not_repeated_and_summary_is_queued_after_not_sent(world):
    uid = await _user(world)
    await world.tick(SLOT)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(SLOT + timedelta(hours=2))
    assert (await _only(world, uid)).reminder_state == "uncertain"
    cl = await _only(world, uid)
    (line,) = await world.lines(cl.id)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    assert (await _only(world, uid)).summary_state is None  # точно не ушло: то же тело ждёт в очереди
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert row.state == "pending" and row.ref_key == f"day_summary:{cl.id}" and "Итог дня" in row.body


async def test_closed_during_outage_is_redrawn_after_recovery(world):
    uid = await _user(world)
    await world.tick(SLOT)
    world.clock.set(msk(2026, 12, 2, 0, 0))
    await world.scheduler.tick(telegram_ok=False)
    cl = await _only(world, uid)
    assert cl.closed_at is not None and not world.rec.sent(EditMessageText)
    world.clock.advance(seconds=30)
    await world.tick()
    assert [e.message_id for e in world.rec.sent(EditMessageText)] == [cl.message_id]
    await world.tick()
    assert len(world.rec.sent(EditMessageText)) == 1


async def test_failed_redraw_is_repeated_and_old_button_answers(world):
    uid = await _user(world)
    await world.tick(SLOT)
    cl = await _only(world, uid)
    (line,) = await world.lines(cl.id)
    world.rec.fail_next(EditMessageText, not_sent_error())
    await world.tick(msk(2026, 12, 2, 0, 0))
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)  # и без повтора кнопка отвечает
    assert world.rec.screen()[0].reply_markup is None
    before = len(world.rec.sent(EditMessageText))
    await world.tick(msk(2026, 12, 2, 0, 1))
    assert len(world.rec.sent(EditMessageText)) == before + 1


# --- видимость в меню и Mini App ----------------------------------------------------------------------


async def _open(world, uid):
    async with world.session_factory() as s:
        return await open_checklists(s, uid, now=world.clock.now())


async def test_undelivered_checklist_is_visible_only_after_failure(world):
    uid = await _user(world)
    world.clock.set(SLOT)
    await world.scheduler._issue()
    assert await _open(world, uid) == []  # обычный только что выданный
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.scheduler._deliver()
    assert [c.delivery_state for c in await _open(world, uid)] == ["pending"]


async def test_checklist_skipped_by_gate_or_outage_is_visible(world):
    uid = await _user(world)
    world.clock.set(SLOT)
    await world.scheduler._issue()
    await _outage(world, SLOT - timedelta(hours=1))
    world.clock.advance(minutes=1)
    assert len(await _open(world, uid)) == 1
    async with world.session_factory() as s:
        await s.execute(update(ServiceOutage).values(ended_at=SLOT))  # кончился до слота — не в счёт
        await s.commit()
    assert await _open(world, uid) == []
    await world.scheduler.tick(telegram_ok=False)
    assert len(await _open(world, uid)) == 1
    assert (await _only(world, uid)).delivery_attempts == 0


# --- ночь: чек-лист -----------------------------------------------------------------------------------


async def test_evening_checklist_delayed_to_night_waits_for_morning(world):
    uid = await _evening(world)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(msk(2026, 12, 1, 21, 0))
    await world.tick(msk(2026, 12, 1, 23, 30))
    await world.tick(msk(2026, 12, 2, 7, 59))
    assert len(_bodies(world)) == 1
    assert (await _only(world, uid)).next_attempt_at == msk(2026, 12, 2, 8, 0)
    await world.tick(msk(2026, 12, 2, 8, 0))
    assert (await _only(world, uid)).delivery_state == "sent"


async def test_outage_log_alone_delays_to_morning(world):
    uid = await _evening(world)
    await _outage(world, msk(2026, 12, 1, 20, 0), msk(2026, 12, 1, 23, 20))
    await world.tick(msk(2026, 12, 1, 23, 30))
    assert _bodies(world) == [] and (await _only(world, uid)).delivery_state == "pending"
    await world.tick(msk(2026, 12, 2, 8, 0))
    assert len(_delivered(world)) == 1


async def test_morning_checklist_with_deadline_before_morning_is_never_sent(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(SLOT)
    await world.tick(msk(2026, 12, 1, 23, 30))
    await world.tick(msk(2026, 12, 2, 0, 0))
    await world.tick(msk(2026, 12, 2, 8, 0))
    first = (await world.checklists(uid))[0]
    assert first.delivery_state == "failed" and first.sent_at is None
    assert not [t for t in _delivered(world) if "30 ноября" in t and "Чек-лист за" in t]
    assert first.excused_reason == "not_delivered"


async def test_night_slot_is_retried_at_once(world):
    uid = await _evening(world, time(23, 30))
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick(msk(2026, 12, 1, 23, 30))
    await world.tick(msk(2026, 12, 1, 23, 31))
    assert (await _only(world, uid)).delivery_state == "sent"


async def test_late_delivery_without_failure_is_sent_at_night(world):
    uid = await _evening(world)
    await world.tick(msk(2026, 12, 1, 23, 30))
    assert (await _only(world, uid)).delivery_state == "sent"


async def test_demo_student_does_not_wait_for_morning(world):
    uid = await _evening(world)
    async with world.session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(is_demo=True))
        await s.commit()
    await _outage(world, msk(2026, 12, 1, 20, 0))
    await world.tick(msk(2026, 12, 1, 23, 30))
    assert (await _only(world, uid)).delivery_state == "sent"


# --- очередь сообщений --------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["week_summary", "stage_image", "offer", "checkpoint", "habit_checks", "access"])
async def test_important_messages_retry_uncertain_up_to_four_times(world, kind):
    uid = await _user(world, levels={})
    await _queue(world, uid, kind)
    _down(world, net_error)
    now = world.clock.now()
    for pause in (1, 5, 15):
        await _outbox_step(world, now)
        row = await _row(world)
        assert (row.state, row.not_before) == ("pending", now + pause * MINUTE)
        await _outbox_step(world, row.not_before - timedelta(seconds=1))
        now = row.not_before
    await _outbox_step(world, now)
    await _outbox_step(world, now + timedelta(hours=1))
    row = await _row(world)
    assert (row.state, row.attempts) == ("uncertain", 4) and len(_bodies(world)) == 4


@pytest.mark.parametrize("kind", ["milestone", "status", "freeze", "survey", "menu"])
async def test_other_messages_retry_only_not_sent(world, kind):
    uid = await _user(world, levels={})
    await _queue(world, uid, kind)
    now = world.clock.now()
    world.rec.fail_next(SendMessage, not_sent_error())
    await _outbox_step(world, now)
    row = await _row(world)
    assert (row.state, row.attempts, row.not_before) == ("pending", 0, now + MINUTE)
    world.rec.fail_next(SendMessage, net_error())
    await _outbox_step(world, now + MINUTE)
    await _outbox_step(world, now + timedelta(hours=1))
    assert (await _row(world)).state == "uncertain" and len(_bodies(world)) == 2


@pytest.mark.parametrize("error", [not_sent_error, net_error])
async def test_order_is_kept_while_first_waits(world, error):
    uid = await _user(world, levels={})
    await _queue(world, uid, ref="a", body="первое")
    await _queue(world, uid, "milestone", ref="b", body="второе")
    now = world.clock.now()
    world.rec.fail_next(SendMessage, error())
    await _outbox_step(world, now)
    await _outbox_step(world, now + timedelta(seconds=30))  # второе готово, первое ещё нет
    await flush_user_outbox(world.bot, world.session_factory, world.clock, uid)
    assert _delivered(world) == []
    await _outbox_step(world, now + MINUTE)
    assert _delivered(world) == ["первое", "второе"]


async def test_offer_sent_twice_is_answered_once(world):
    from tests.test_progression import WALK, offers, setup
    from tests.test_progression_bot import deliver_week, last_with

    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await deliver_week(world, uid, 1, {"activity": 3})
    await deliver_week(world, uid, 2, {"activity": 3})
    world.rec.fail_next(SendMessage, net_error())  # итог недели
    await world.tick(msk(2026, 12, 15, 8, 0))
    await world.tick(msk(2026, 12, 15, 8, 1))
    msg, _ = last_with(world, "po:")
    (offer,) = await offers(world, uid, "raise_frequency")
    await world.press(f"po:{offer.id}:f:5", message_id=msg.id)
    edits = len(world.rec.sent(EditMessageText))
    await world.press(f"po:{offer.id}:f:4", message_id=msg.id + 1000)  # копия того же предложения
    assert [o.status for o in await offers(world, uid)] == ["answered"]
    assert len(world.rec.sent(EditMessageText)) == edits
    assert WALK  # сценарий прогрессии взят из test_progression


async def test_recover_requeues_only_repeatable_within_limit(world):
    uid = await _user(world, levels={})
    for ref, kind, attempts in (("a", "week_summary", 1), ("b", "week_summary", 4), ("c", "milestone", 1)):
        await _queue(world, uid, kind, ref=ref)
        async with world.session_factory() as s:
            await s.execute(update(BotOutbox).where(BotOutbox.ref_key == ref).values(state="sending", attempts=attempts))
            await s.commit()
    await world.new_scheduler().recover()
    assert [r.state for r in await outbox_of(world)] == ["pending", "uncertain", "uncertain"]


async def test_message_delayed_by_failure_waits_for_morning_reply_does_not(world):
    uid = await _user(world, levels={})
    world.clock.set(msk(2026, 12, 1, 22, 59))
    await _queue(world, uid, ref="a", body="итог")
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick()
    world.clock.set(msk(2026, 12, 1, 23, 30))
    await world.tick()
    await _queue(world, uid, "status", ref="b", body="ответ на действие")
    await flush_user_outbox(world.bot, world.session_factory, world.clock, uid)
    assert _delivered(world) == ["ответ на действие"]
    assert (await _row(world, "a")).not_before == msk(2026, 12, 2, 8, 0)
    await world.tick(msk(2026, 12, 2, 8, 0))
    assert _delivered(world) == ["ответ на действие", "итог"]


async def test_outage_log_delays_queued_message(world):
    uid = await _user(world, levels={})
    world.clock.set(msk(2026, 12, 1, 22, 0))
    await _queue(world, uid)
    await _outage(world, msk(2026, 12, 1, 22, 0), msk(2026, 12, 1, 23, 20))
    await world.tick(msk(2026, 12, 1, 23, 30))
    assert _bodies(world) == [] and (await _row(world)).not_before == msk(2026, 12, 2, 8, 0)


async def test_night_reply_that_failed_is_retried_at_night(world):
    uid = await _user(world, levels={})
    world.clock.set(msk(2026, 12, 2, 2, 0))
    await _queue(world, uid, "status")
    world.rec.fail_next(SendMessage, not_sent_error())
    await flush_user_outbox(world.bot, world.session_factory, world.clock, uid)
    await world.tick(msk(2026, 12, 2, 2, 1))
    assert (await _row(world)).state == "sent"


async def test_demo_release_keeps_retry_pause(world):
    uid = await _user(world, levels={})
    async with world.session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(is_demo=True))
        await s.commit()
    await _queue(world, uid)
    await _queue(world, uid, ref="morning", not_before=world.clock.now() + timedelta(hours=5))
    world.rec.fail_next(SendMessage, net_error())
    await world.tick()
    paused = (await _row(world)).not_before
    await release_demo_outbox(world.session_factory, world.clock.now())
    assert (await _row(world)).not_before == paused
    assert (await _row(world, "morning")).not_before == world.clock.now()


async def test_trainer_not_sent_is_retried_uncertain_is_not(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    actor = await admin_id(world)
    await assign(world, uid, "coach_one", actor)
    await write(world)
    await confirm(world, uid, actor)
    await queue(world, uid, "t:1", "первое")
    world.rec.fail_next(SendMessage, not_sent_error())
    await world.tick()
    (note,) = await db_all(world, TrainerNotification)
    assert (note.state, note.not_before) == ("pending", world.clock.now() + MINUTE)
    world.clock.advance(minutes=1)
    world.rec.fail_next(SendMessage, net_error())
    await world.tick()
    assert (await db_all(world, TrainerNotification))[0].state == "uncertain"


# --- защита прохода -----------------------------------------------------------------------------------


async def _fifty(world):
    world.clock.set(msk(2026, 12, 1, 7, 0))
    ids = [await create_user(world, telegram_id=5000 + i, start_date=START, levels=VEG) for i in range(50)]
    return ids


def _calls(world):
    return len(world.rec.calls)


@pytest.mark.parametrize("error,limit", [(net_error, 2), (TimeoutError, 2), (not_sent_error, 1)])
async def test_hanging_telegram_stops_sending_but_not_database(world, error, limit):
    ids = await _fifty(world)
    await world.tick(SLOT)  # 30 ноября доставлены
    for uid in ids:
        await _queue(world, uid, ref=f"w{uid}")
    for method in (SendMessage, EditMessageText):
        _down(world, error, method)
    for at in (msk(2026, 12, 1, 10, 30), msk(2026, 12, 2, 0, 0), msk(2026, 12, 2, 8, 30)):
        before = _calls(world)
        await world.tick(at)
        assert _calls(world) - before <= limit
    for uid in ids:
        first, second = await world.checklists(uid)
        assert first.closed_at is not None and second.delivery_state in ("pending", "uncertain")


async def test_failed_probe_sends_nothing_and_keeps_states(world):
    ids = await _fifty(world)
    world.clock.set(SLOT)
    await world.scheduler.tick(telegram_ok=False)
    assert _calls(world) == 0
    for uid in ids:
        cl = await _only(world, uid)
        assert (cl.delivery_state, cl.delivery_attempts, cl.reminder_state) == ("pending", 0, None)
    await world.tick(SLOT + MINUTE)
    assert _calls(world) == 50


@pytest.mark.parametrize("error", [forbidden, net_error])
async def test_one_failing_student_does_not_stop_others(world, error):
    await _fifty(world)
    world.rec.fail_next(SendMessage, error())
    await world.tick(SLOT)
    assert len(_delivered(world)) == 49


async def test_reminders_wait_without_state_change(world):
    uid = await _user(world)
    await world.tick(SLOT)
    world.clock.set(SLOT + timedelta(hours=2))
    await world.scheduler.tick(telegram_ok=False)
    assert (await _only(world, uid)).reminder_state is None


async def test_checklist_row_is_untouched_by_parallel_ticks(world):
    uid = await _user(world)
    world.clock.set(SLOT)
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    assert (await _only(world, uid)).delivery_attempts == 1


async def test_rate_limit_is_not_a_failure_for_night(world):
    uid = await _evening(world, time(22, 59))
    world.rec.fail_next(SendMessage, retry_after(120))
    await world.tick(msk(2026, 12, 1, 22, 59))
    await world.tick(msk(2026, 12, 1, 23, 2))
    assert (await _only(world, uid)).delivery_state == "sent"


async def test_broken_redraws_do_not_block_new_messages(world):
    for telegram_id in (777, 778):
        await _user(world, telegram_id=telegram_id)
    await world.tick(SLOT)
    _down(world, net_error, EditMessageText)
    await world.tick(msk(2026, 12, 2, 0, 0))  # обе правки без ответа
    uid = (await db_all(world, TelegramUser))[0].id
    await _queue(world, uid)
    await world.tick(msk(2026, 12, 2, 8, 0))
    assert (await _row(world)).state == "sent"
