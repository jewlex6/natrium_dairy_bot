"""Статус программы в Telegram на границе периода."""

from datetime import date, time, timedelta

import pytest
from sqlalchemy import select

from natrium.models import AccessPeriod, BotText, Checklist, ProgramWeek
from natrium.services.access import format_access_end, grant_access
from natrium.services.schedule import EVENING
from natrium.services.survey import ensure_survey, load_form
from tests.factories import HABITS, authorization, create_user, habit_client, make_world, msk, open_page
from tests.test_checklist import _three_lines
from tests.test_hybrid_bot import app_pages


async def test_local_end_and_slot_exactly_at_cutoff(session_factory, clock, settings, tmp_path, monkeypatch):
    settings = settings.model_copy(update={"support_contact": None})
    world = await make_world(session_factory, clock, settings)
    tz = "Asia/Kathmandu"
    clock.set(msk(2026, 12, 8, 18, tz=tz))
    ends_at = clock.now() + timedelta(days=1)
    await create_user(
        world, tz=tz, mode=EVENING, checklist_time=time(18), start_date=date(2026, 12, 9), access_days=1,
    )
    async with session_factory.begin() as session:
        message = await session.get(BotText, "access.active")
        message.body = "<b>Участие открыто.</b>"

    clock.set(ends_at - timedelta(seconds=1))
    expected_end = format_access_end(ends_at, tz)
    assert "18:00:00" in expected_end and tz in expected_end
    await world.command("/checklist")
    assert "<b>Участие открыто.</b>" in world.sends()[-1].text
    assert expected_end in world.sends()[-1].text
    headers = authorization(777, clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        home = await open_page(client, headers, "home")
        [slot] = [card for card in home["cards"] if card.get("title") == "Следующий чек-лист"]
        assert "До окончания доступа" in slot["text"]
        clock.set(ends_at)
        assert (await client.get(HABITS, headers=headers)).status_code == 403
    clock.set(ends_at - timedelta(seconds=1))
    await world.command("/checklist")
    assert "До окончания доступа" in world.sends()[-1].text
    assert "Следующий придёт" not in world.sends()[-1].text

    clock.set(ends_at)
    await world.command("/start")
    expired = world.sends()[-1].text
    assert expected_end in expired and "Доступ закончился" in expired
    assert "администратору программы" in expired and "организатора" in expired


async def test_last_delivered_checklist_and_stage_timing_after_expiry(world, session_factory, clock):
    user_id, checklist, lines = await _three_lines(world)
    ends_at = clock.now() + timedelta(seconds=1)
    async with session_factory.begin() as session:
        period = await session.scalar(select(AccessPeriod).where(AccessPeriod.user_id == user_id))
        period.ends_at = ends_at
        row = await session.get(Checklist, checklist.id)
        row.program_day_index = 27

    clock.set(ends_at)
    await world.command("/checklist")
    body = world.sends()[-1].text
    assert "27 из 28" in body and "после закрытия 28-го" in body and "возобновления" in body
    assert "Доступ закончился" in body
    assert world.sends()[-1].reply_markup.inline_keyboard
    await world.press(f"cl:{lines[0].id}:d", message_id=checklist.message_id)
    assert (await world.lines(checklist.id))[0].answer == "done"

    clock.set(checklist.deadline_at)
    await world.press(f"cl:{lines[1].id}:d", message_id=checklist.message_id)
    assert (await world.lines(checklist.id))[1].answer is None
    await world.command("/stats")
    stats_reply = world.sends()[-1]
    assert "Доступ закончился" in stats_reply.text
    [[button]] = stats_reply.reply_markup.inline_keyboard
    assert button.text == "Проверить доступ" and app_pages(stats_reply.reply_markup) == {"home"}
    await world.command("/delete_data")
    assert world.sends()[-1].reply_markup.inline_keyboard


@pytest.mark.parametrize("delivery_state", ["failed", "pending"])
async def test_issued_checklist_can_be_reopened_across_access_gap(world, session_factory, clock, delivery_state):
    user_id, checklist, _ = await _three_lines(world)
    ends_at = clock.now() + timedelta(seconds=1)
    async with session_factory.begin() as session:
        period = await session.scalar(select(AccessPeriod).where(AccessPeriod.user_id == user_id))
        period.ends_at = ends_at
        row = await session.get(Checklist, checklist.id)
        row.delivery_state, row.sent_at, row.message_id = delivery_state, None, None

    callback = f"cl:open:{checklist.id}"
    if delivery_state == "pending":
        before = len(world.sends())
        await world.press(callback)
        assert len(world.sends()) == before  # Доставка текущей цепочки ещё в очереди.
        clock.set(ends_at + timedelta(seconds=1))
        async with session_factory.begin() as session:
            await grant_access(session, user_id=user_id, request_key="period-reopen-renewal", now=clock.now(), days=1)
    else:
        clock.set(ends_at)

    before = len(world.sends())
    await world.press(callback, telegram_id=888)
    assert len(world.sends()) == before
    if delivery_state == "failed":
        await world.command("/checklist")
        assert "Доступ закончился" in world.sends()[-1].text
    else:
        await world.press(callback)
    assert len(world.sends()) == before + 1
    assert world.sends()[-1].reply_markup.inline_keyboard
    async with session_factory.begin() as session:
        row = await session.get(Checklist, checklist.id)
        assert row.delivery_state == "sent" and row.message_id is not None

    clock.set(checklist.deadline_at)
    before = len(world.sends())
    await world.press(callback)
    assert len(world.sends()) == before


async def test_closed_day_28_without_day_29_shows_completed_stage(world, session_factory, clock):
    user_id, checklist, _ = await _three_lines(world)
    clock.set(checklist.deadline_at)
    async with session_factory.begin() as session:
        period = await session.scalar(select(AccessPeriod).where(AccessPeriod.user_id == user_id))
        period.ends_at = clock.now()
        row = await session.get(Checklist, checklist.id)
        row.program_day_index, row.program_week, row.week_day = 28, 4, 7
        row.closed_at = clock.now()
    await world.command("/start")
    start = world.sends()[-1]
    assert "Доступ закончился" in start.text and "28 из 28" not in start.text
    assert start.reply_markup.inline_keyboard[0][0].text == "Проверить доступ"
    await world.command("/checklist")
    body = world.sends()[-1].text
    assert "28 из 28" in body and "Последний чек-лист закрыт" in body
    assert "после закрытия" not in body.lower()

    async with session_factory.begin() as session:
        session.add(ProgramWeek(
            user_id=user_id, program_week=4, stage=1,
            first_report_date=checklist.report_date - timedelta(days=6), last_report_date=checklist.report_date,
            days=7, completed_days=7, closed_at=clock.now(),
        ))
    await world.command("/checklist")
    body = world.sends()[-1].text
    assert "Этап 1 завершён" in body
    assert "после возобновления доступа" in body
    assert "0 из 28" not in body and "итог и опрос придут" not in body.lower()


async def test_existing_survey_can_finish_at_expiry_without_contact(session_factory, clock, settings):
    world = await make_world(session_factory, clock, settings.model_copy(update={"support_contact": None}))
    tz = "Pacific/Honolulu"
    user_id = await create_user(world, tz=tz, access_days=1)
    async with session_factory.begin() as session:
        survey_id = await ensure_survey(session, user_id, stage=1)
        questions = (await load_form(session)).questions
    clock.advance(days=1)
    for question in questions:
        await world.press(f"sv:{survey_id}:{question.key}:{question.options[0].key}")
    body = world.rec.timeline[-1].text
    assert format_access_end(clock.now(), tz) in body
    assert "Доступ закончился" in body and "Прогресс сохранён" in body
    assert "организатора" in body and "Следующий чек-лист придёт" not in body
