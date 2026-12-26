"""Планировщик: идемпотентность, сбои Telegram, восстановление, напоминания, доступ (10.7, 10.8)."""

import asyncio
from datetime import date, time, timedelta

from aiogram.methods import SendMessage
from sqlalchemy import update

from natrium.models import Checklist, UserProfile
from tests.factories import renew_access
from natrium.services.schedule import EVENING
from tests.factories import create_user, msk
from tests.telegram import forbidden, net_error, retry_after, server_error

START = date(2026, 11, 30)
FIRST_SLOT = msk(2026, 12, 1, 8, 30)  # слот чек-листа за 30 ноября


async def _user(world, **kw):
    world.clock.set(msk(2026, 12, 1, 7, 0))
    kw.setdefault("start_date", START)
    kw.setdefault("levels", {"nutrition.vegetables": {}, "activity.walk_20": {}})
    return await create_user(world, **kw)


async def _only(world, uid) -> Checklist:
    (cl,) = await world.checklists(uid)
    return cl


def _reminders(world):
    return [m for m in world.sends() if "ещё ждёт отметок" in m.text]


def _checklist_messages(world):
    return [m for m in world.sends() if "Чек-лист за" in m.text and "ещё ждёт" not in m.text]


async def test_repeated_and_parallel_ticks_single_checklist_and_message(world):
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    await world.tick()
    await world.tick()
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    cl = await _only(world, uid)
    assert cl.delivery_state == "sent" and cl.message_id is not None and cl.delivery_attempts == 1
    assert len(_checklist_messages(world)) == 1

    # параллельные tick в момент выдачи следующего чек-листа
    world.clock.set(msk(2026, 12, 2, 8, 30))
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    assert len(await world.checklists(uid)) == 2 and len(_checklist_messages(world)) == 2


async def test_nothing_before_slot_and_first_slot_rule(world):
    uid = await _user(world)
    await world.tick(msk(2026, 12, 1, 8, 29))
    assert await world.checklists(uid) == []
    await world.tick(FIRST_SLOT)
    assert len(await world.checklists(uid)) == 1


async def test_no_check_list_without_onboarding(world):
    uid = await _user(world, onboarded=False)
    await world.tick(FIRST_SLOT)
    assert await world.checklists(uid) == [] and not world.sends()


async def test_recover_after_crash_in_sending(world):
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    async with world.session_factory() as s:  # «упали» посреди вызова: состояние sending, сообщение не записано
        await s.execute(update(Checklist).values(delivery_state="sending", message_id=None, sent_at=None,
                                                  reminder_state="sending", summary_state="sending"))
        await s.commit()
    await world.tick()
    assert (await _only(world, uid)).delivery_state == "sending"  # без recover tick его не трогает
    await world.new_scheduler().recover()
    cl = await _only(world, uid)
    assert (cl.delivery_state, cl.reminder_state, cl.summary_state) == ("uncertain", "uncertain", "uncertain")
    await world.tick()
    cl = await _only(world, uid)
    assert cl.delivery_state == "sent" and cl.message_id is not None
    assert cl.reminder_state == "uncertain"  # напоминание после восстановления не повторяется
    assert len(_checklist_messages(world)) == 2  # возможный дубль допустим: at-least-once


async def test_network_failure_makes_uncertain_then_retries(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, net_error())
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    assert cl.delivery_state == "uncertain" and cl.delivery_attempts == 1
    assert cl.next_attempt_at == FIRST_SLOT + timedelta(seconds=60) and cl.last_error == "TelegramNetworkError"
    await world.tick(FIRST_SLOT + timedelta(seconds=30))  # пауза не прошла
    assert (await _only(world, uid)).delivery_state == "uncertain"
    await world.tick(FIRST_SLOT + timedelta(seconds=60))
    cl = await _only(world, uid)
    assert cl.delivery_state == "sent" and cl.delivery_attempts == 2 and cl.message_id is not None


async def test_server_errors_exhaust_attempts_then_failed_at_deadline(world):
    uid = await _user(world)
    for _ in range(3):
        world.rec.fail_next(SendMessage, server_error())
    now = FIRST_SLOT
    for _ in range(5):
        await world.tick(now)
        now += timedelta(seconds=60)
    cl = await _only(world, uid)
    assert cl.delivery_state == "uncertain" and cl.delivery_attempts == 3  # больше трёх попыток нет
    assert len(world.rec.sent(SendMessage)) == 3
    await world.tick(msk(2026, 12, 2, 0, 0))  # дедлайн: недоставленный → failed, строки missed
    cl = await _only(world, uid)
    assert cl.delivery_state == "failed" and cl.closed_at is not None


async def test_forbidden_is_failed_without_retry(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, forbidden())
    await world.tick(FIRST_SLOT)
    await world.tick(FIRST_SLOT + timedelta(minutes=10))
    cl = await _only(world, uid)
    assert cl.delivery_state == "failed" and "TelegramForbiddenError" in cl.last_error
    assert len(world.rec.sent(SendMessage)) == 1


async def test_retry_after_returns_to_pending_without_spending_attempt(world):
    uid = await _user(world)
    world.rec.fail_next(SendMessage, retry_after(7))
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    assert cl.delivery_state == "pending" and cl.delivery_attempts == 0
    assert cl.next_attempt_at == FIRST_SLOT + timedelta(seconds=7)
    await world.tick(FIRST_SLOT + timedelta(seconds=6))
    assert len(world.rec.sent(SendMessage)) == 1
    await world.tick(FIRST_SLOT + timedelta(seconds=7))
    assert (await _only(world, uid)).delivery_state == "sent"


async def test_single_reminder_after_two_hours(world):
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    await world.tick(msk(2026, 12, 1, 10, 29))
    assert _reminders(world) == []
    await asyncio.gather(world.tick(msk(2026, 12, 1, 10, 30)), world.tick())
    (reminder,) = _reminders(world)
    cl = await _only(world, uid)
    assert reminder.reply_markup.inline_keyboard[0][0].callback_data == f"cl:open:{cl.id}"
    assert "пн, 30 ноября" in reminder.text and cl.reminder_state == "sent"
    await world.tick(msk(2026, 12, 1, 12, 0))
    assert len(_reminders(world)) == 1


async def test_reminder_not_sent_when_completed(world):
    uid = await _user(world, levels={"nutrition.vegetables": {}})
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    (line,) = await world.lines(cl.id)
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    await world.tick(msk(2026, 12, 1, 11, 0))
    assert _reminders(world) == [] and (await _only(world, uid)).reminder_state is None


async def test_reminder_disabled_is_skipped(world):
    uid = await _user(world, reminders=False)
    await world.tick(FIRST_SLOT)
    await world.tick(msk(2026, 12, 1, 10, 30))
    assert _reminders(world) == [] and (await _only(world, uid)).reminder_state == "skipped"


async def test_reminder_after_23_is_skipped_evening_mode(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    uid = await create_user(world, mode=EVENING, checklist_time=time(21, 1), start_date=date(2026, 12, 1),
                            levels={"nutrition.vegetables": {}})
    await world.tick(msk(2026, 12, 1, 21, 1))
    await world.tick(msk(2026, 12, 1, 23, 1))
    assert _reminders(world) == [] and (await _only(world, uid)).reminder_state == "skipped"


async def test_reminder_uncertain_is_not_repeated(world):
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    world.rec.fail_next(SendMessage, net_error())
    await world.tick(msk(2026, 12, 1, 10, 30))
    assert (await _only(world, uid)).reminder_state == "uncertain"
    await world.tick(msk(2026, 12, 1, 11, 30))
    assert len(_reminders(world)) == 1  # одна попытка (упавшая), повтора нет


async def test_reminder_forbidden_failed_and_retry_after_retries(world):
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    world.rec.fail_next(SendMessage, retry_after(5))
    await world.tick(msk(2026, 12, 1, 10, 30))
    assert (await _only(world, uid)).reminder_state is None  # точно не доставлено — повторим
    world.rec.fail_next(SendMessage, forbidden())
    await world.tick(msk(2026, 12, 1, 10, 31))
    assert (await _only(world, uid)).reminder_state == "failed"


async def test_summary_failure_is_not_retried(world):
    uid = await _user(world, levels={"nutrition.vegetables": {}})
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    (line,) = await world.lines(cl.id)
    world.rec.fail_next(SendMessage, net_error())
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    assert (await _only(world, uid)).summary_state == "uncertain"
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    assert len([m for m in world.sends() if "Итог дня" in m.text]) == 1  # единственная (упавшая) попытка


# --- 10.8 доступ ------------------------------------------------------------------------------------

async def test_access_expiry_stops_new_checklists(world):
    uid = await _user(world, access_days=2)  # с 1 дек 07:00 до 3 дек 07:00
    await world.tick(FIRST_SLOT)
    await world.tick(msk(2026, 12, 2, 8, 30))
    assert len(await world.checklists(uid)) == 2
    sent_before = len(world.sends())
    await world.tick(msk(2026, 12, 3, 8, 30))
    await world.tick(msk(2026, 12, 4, 8, 30))
    assert len(await world.checklists(uid)) == 2
    [paused] = world.sends()[sent_before:]  # новых чек-листов нет, только одно сообщение об окончании доступа
    assert paused.text.startswith("⏸ Доступ на паузе")


async def test_issued_checklist_answerable_after_access_expiry_and_no_reminder(world):
    # доступ до 1 декабря 09:00; чек-лист выдан в 08:30 (дедлайн 2 декабря 00:00)
    uid = await _user(world, access_days=1)  # с 1 дек 07:00 до 2 дек 07:00
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    assert cl.deadline_at == msk(2026, 12, 2, 0, 0)
    # доступ закончился «посреди»: сдвигаем период, чтобы он кончился до напоминания (10:30)
    async with world.session_factory() as s:
        from natrium.models import AccessPeriod

        await s.execute(update(AccessPeriod).values(ends_at=msk(2026, 12, 1, 9, 0)))
        await s.commit()
    await world.tick(msk(2026, 12, 1, 10, 30))
    assert _reminders(world) == [] and (await _only(world, uid)).reminder_state == "skipped"
    lines = await world.lines(cl.id)
    await world.press(f"cl:{lines[0].id}:d", message_id=cl.message_id)  # отметка работает без доступа
    assert (await world.lines(cl.id))[0].answer == "done"


async def test_renewal_continues_program_days_without_gap_or_new_onboarding(world):
    uid = await _user(world, access_days=3)  # 1 дек 07:00 → 4 дек 07:00
    for day in (1, 2, 3):
        await world.tick(msk(2026, 12, day, 8, 30))
    assert [c.program_day_index for c in await world.checklists(uid)] == [1, 2, 3]
    await world.tick(msk(2026, 12, 4, 8, 30))
    await world.tick(msk(2026, 12, 5, 8, 30))
    assert len(await world.checklists(uid)) == 3
    world.clock.set(msk(2026, 12, 6, 10, 0))
    async with world.session_factory() as s:
        period = await renew_access(s, uid, now=world.clock.now())
        assert period.starts_at == world.clock.now()
        await s.commit()
    await world.tick()  # слот за 5 дек (6 дек 8:30) уже прошёл без доступа — исключён
    assert len(await world.checklists(uid)) == 3
    await world.tick(msk(2026, 12, 7, 8, 30))
    checklists = await world.checklists(uid)
    assert [c.report_date for c in checklists][-1] == date(2026, 12, 6)
    assert [c.program_day_index for c in checklists] == [1, 2, 3, 4]
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        assert profile.onboarding_step == "done"


async def test_checklist_without_lines_sends_challenge_only_on_first_day(world, monkeypatch):
    async def no_lines(*args, **kwargs):
        return []

    monkeypatch.setattr("natrium.services.checklists._compose_lines", no_lines)
    uid = await _user(world)
    await world.tick(FIRST_SLOT)
    cl = await _only(world, uid)
    assert cl.message_id is not None and cl.completed_at is not None
    assert await world.lines(cl.id) == []
    [message] = _checklist_messages(world)
    assert "Мини-челленджи недели: выполнено 0 из 2" in message.text
    await world.tick(msk(2026, 12, 2, 8, 30))
    second = (await world.checklists(uid))[-1]
    assert second.message_id is None and second.completed_at is not None
    assert await world.lines(second.id) == [] and len(_checklist_messages(world)) == 1
