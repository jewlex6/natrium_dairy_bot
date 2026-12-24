"""Досрочная выдача чек-листа («Отправить сейчас»): лимит, открытые чек-листы, неделя, гонки, миграция."""

import asyncio
from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from sqlalchemy import select, text, update

from natrium.cli import alembic_config
from natrium.models import AccessPeriod, ProgramWeek, UserProfile, UserRewards
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.schedule import EVENING, MORNING, deadline_for
from tests.factories import (
    HABITS, authorization, create_user, habit_client, mark, msk, open_page, play_week, slot_of,
)

LEVELS = {"nutrition.vegetables": {}, "activity.walk_20": {}}
NOTICE = "Чек-лист придёт в Telegram в течение минуты"
FILL_FIRST = "Сначала заполните текущий чек-лист"
CLOSES = "Текущий чек-лист закроется для отметок"
SENDING = "Отправляем в Telegram"
ONCE = "Отправить досрочно можно раз в день"

# режим → (время слота, первый отчётный день, момент после первого слота и до следующего в тот же день)
MODES = {
    MORNING: (time(8, 30), date(2026, 11, 30), msk(2026, 12, 2, 7, 0)),
    EVENING: (time(21, 0), date(2026, 11, 30), msk(2026, 12, 1, 7, 0)),
}


@pytest.fixture
async def client(world, tmp_path, monkeypatch):
    async with habit_client(world, tmp_path, monkeypatch) as client:
        yield client


async def student(world, mode=MORNING, **kw) -> int:
    """Ученик с первым чек-листом за 30 ноября, выданным в слот."""
    at, start, _ = MODES[mode]
    world.clock.set(msk(2026, 11, 30, 7, 0))
    kw.setdefault("levels", LEVELS)
    uid = await create_user(world, mode=mode, checklist_time=at, start_date=start, **kw)
    await world.tick(slot_of(start, mode, at))
    assert [c.report_date for c in await world.checklists(uid)] == [start]
    return uid


async def fill(world, uid):
    cl = (await world.checklists(uid))[-1]
    for line in await world.lines(cl.id):
        await mark(world, uid, line.id, "d")


async def close_first(world, uid, mode=MORNING) -> None:
    """Первый чек-лист заполнен и закрыт по дедлайну; часы — до следующего слота."""
    await fill(world, uid)
    await world.tick(deadline_for(date(2026, 11, 30), mode, "Europe/Moscow"))
    world.clock.set(MODES[mode][2] if mode == MORNING else msk(2026, 12, 1, 13, 0))


def headers(world):
    return authorization(777, world.clock.now())


async def next_view(world, client) -> dict:
    home = await open_page(client, headers(world), "home")
    [view] = [c["view"] for c in home["cards"] if c.get("view", {}).get("type") == "next_checklist"]
    return view


async def press(world, client, token: str):
    return await client.post(HABITS, headers=headers(world), json={"action": token})


async def send_now(world, client) -> str:
    view = await next_view(world, client)
    token = view["send"]["action"]
    response = await press(world, client, token)
    assert response.status_code == 200, response.text
    assert response.json()["notice"] == NOTICE
    return token


async def profile_of(world, uid) -> UserProfile:
    async with world.session_factory() as s:
        return await s.get(UserProfile, uid)


def messages(world):
    return [m for m in world.sends() if "Чек-лист за" in m.text and "ещё ждёт" not in m.text]


@pytest.mark.parametrize("mode", [MORNING, EVENING])
async def test_send_now_issues_once_and_keeps_schedule(world, client, mode):
    uid = await student(world, mode)
    await close_first(world, uid, mode)
    at = MODES[mode][0]
    report = date(2026, 12, 1)
    assert world.clock.now() < slot_of(report, mode, at)
    view = await next_view(world, client)
    assert view["send"]["label"] == "Отправить сейчас" and "note" not in view
    await send_now(world, client)
    pending = await next_view(world, client)
    assert "send" not in pending and pending["note"] == SENDING

    now = world.clock.now()
    await world.tick()
    await world.tick()
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    _, early = await world.checklists(uid)
    assert early.report_date == report and early.delivery_state == "sent"
    assert early.scheduled_for == now and early.created_at == now
    assert early.deadline_at == deadline_for(report, mode, "Europe/Moscow")
    assert await world.lines(early.id) and len(messages(world)) == 2
    assert (await profile_of(world, uid)).early_checklist_requested_at is None
    assert (await next_view(world, client)).get("send") is None

    await fill(world, uid)
    await world.tick(slot_of(report, mode, at))  # обычный слот: дубля нет
    assert len(await world.checklists(uid)) == 2
    await world.tick(slot_of(report + timedelta(days=1), mode, at))
    assert [c.report_date for c in await world.checklists(uid)][-1] == report + timedelta(days=1)
    assert len(messages(world)) == 3


async def test_once_per_local_day_and_available_next_day(world, client):
    uid = await student(world, EVENING)
    await fill(world, uid)
    world.clock.set(msk(2026, 12, 1, 0, 10))  # вчерашний чек-лист открыт до полудня
    token = await send_now(world, client)
    await world.tick()
    await fill(world, uid)

    view = await next_view(world, client)
    assert "send" not in view and view["note"] == ONCE
    assert (await press(world, client, token)).status_code == 409

    world.clock.set(msk(2026, 12, 2, 0, 10))
    view = await next_view(world, client)
    assert view["send"] and view["note"] == CLOSES
    assert (await press(world, client, token)).status_code == 409


@pytest.mark.parametrize("home_tz, away_tz", [
    ("Pacific/Pago_Pago", "Asia/Kamchatka"),  # на восток: в новом поясе уже следующая дата
    ("Europe/Moscow", "Pacific/Pago_Pago"),  # на запад
])
async def test_timezone_change_does_not_reset_the_daily_limit(world, client, home_tz, away_tz):
    uid = await student(world)
    await close_first(world, uid)  # 2 декабря 07:00 МСК: в Pago Pago ещё 1 декабря, в Москве и на Камчатке 2 декабря

    async def move(tz):
        async with world.session_factory() as s:
            await s.execute(update(UserProfile).where(UserProfile.user_id == uid).values(timezone=tz))
            await s.commit()

    await move(home_tz)
    token = await send_now(world, client)
    await world.tick()
    await fill(world, uid)
    assert len(await world.checklists(uid)) == 2

    used_at = world.clock.now()
    await move(away_tz)
    view = await next_view(world, client)
    assert "send" not in view and view["note"] == ONCE
    assert (await press(world, client, token)).status_code == 409
    await world.tick()
    assert len(await world.checklists(uid)) == 2
    assert (await profile_of(world, uid)).early_checklist_used_at == used_at

    # Следующий местный день в новом поясе: кнопка снова доступна.
    local = used_at.astimezone(ZoneInfo(away_tz))
    world.clock.set((local + timedelta(days=1)).replace(hour=7, minute=0))  # до утреннего слота
    assert (await next_view(world, client))["send"]


async def test_incomplete_open_checklist_blocks(world, client):
    uid = await student(world)
    world.clock.set(msk(2026, 12, 1, 12, 0))
    view = await next_view(world, client)
    assert "send" not in view and view["note"] == FILL_FIRST
    await world.tick()
    assert len(await world.checklists(uid)) == 1


async def test_completed_open_checklist_is_closed_and_progress_kept(world, client):
    uid = await student(world)
    await fill(world, uid)
    world.clock.set(msk(2026, 12, 1, 12, 0))
    async with world.session_factory() as s:
        before = await s.get(UserRewards, uid)
    view = await next_view(world, client)
    assert view["note"] == CLOSES
    await send_now(world, client)
    await world.tick()
    old, new = await world.checklists(uid)
    assert old.closed_at is not None and old.deadline_at == world.clock.now()
    assert new.report_date == date(2026, 12, 1) and new.closed_at is None and new.delivery_state == "sent"
    assert {line.answer for line in await world.lines(old.id)} == {"done"}
    async with world.session_factory() as s:
        after = await s.get(UserRewards, uid)
    assert before.streak >= 1
    assert (after.streak, after.points, after.freezes) == (before.streak, before.points, before.freezes)


async def test_week_closes_before_first_day_of_next_week(world, client):
    world.clock.set(msk(2026, 11, 30, 7, 0))
    uid = await create_user(world, levels=LEVELS, start_date=date(2026, 11, 30))
    await play_week(world, uid, date(2026, 11, 30), close=False)
    await fill(world, uid)
    world.clock.set(msk(2026, 12, 7, 12, 0))  # седьмой чек-лист ещё открыт
    await send_now(world, client)
    await world.tick()
    cls = await world.checklists(uid)
    assert len(cls) == 8 and cls[-2].closed_at is not None
    assert (cls[-1].program_week, cls[-1].week_day, cls[-1].report_date) == (2, 1, date(2026, 12, 7))
    async with world.session_factory() as s:
        week = await s.scalar(select(ProgramWeek).where(ProgramWeek.user_id == uid, ProgramWeek.program_week == 1))
    assert week is not None and week.closed_at <= cls[-1].created_at


async def test_future_report_day_is_not_available(world, client):
    uid = await student(world, EVENING)
    await fill(world, uid)
    world.clock.set(msk(2026, 11, 30, 23, 0))  # следующий чек-лист — за 1 декабря
    view = await next_view(world, client)
    assert "send" not in view and "note" not in view


async def set_access_end(world, uid, moment):
    async with world.session_factory() as s:
        await s.execute(update(AccessPeriod).where(AccessPeriod.user_id == uid).values(ends_at=moment))
        await s.commit()


async def test_access_ending_before_slot_hides_button(world, client):
    uid = await student(world)
    await close_first(world, uid)
    await set_access_end(world, uid, msk(2026, 12, 2, 8, 0))
    home = await open_page(client, headers(world), "home")
    assert not [c for c in home["cards"] if c.get("view", {}).get("type") == "next_checklist"]


@pytest.mark.parametrize("lost", ["access", "slot_passed"])
async def test_lost_conditions_return_the_attempt(world, client, lost):
    uid = await student(world)
    await close_first(world, uid)
    await send_now(world, client)
    if lost == "access":
        await set_access_end(world, uid, world.clock.now())
        await world.tick()
        assert len(await world.checklists(uid)) == 1
    else:  # планировщик стоял до обычного слота: чек-лист выдаёт обычный шаг
        await world.tick(msk(2026, 12, 2, 8, 30))
        [_, normal] = await world.checklists(uid)
        assert normal.scheduled_for == msk(2026, 12, 2, 8, 30)
    profile = await profile_of(world, uid)
    assert profile.early_checklist_requested_at is None and profile.early_checklist_used_at is None


async def test_lost_conditions_reject_the_button(world, client):
    uid = await student(world)
    await close_first(world, uid)
    token = (await next_view(world, client))["send"]["action"]
    world.clock.set(msk(2026, 12, 2, 8, 30))
    assert (await press(world, client, token)).status_code == 409
    assert (await profile_of(world, uid)).early_checklist_used_at is None


async def test_data_reset_clears_the_request(world, client):
    uid = await student(world)
    await close_first(world, uid)
    await send_now(world, client)
    async with world.session_factory() as s:
        token = await request_deletion(s, uid, world.clock)
        await s.commit()
    async with world.session_factory() as s:
        assert await resolve_deletion(s, uid, token, world.clock, confirm=True, default_timezone="Europe/Moscow")
        await s.commit()
    profile = await profile_of(world, uid)
    assert profile.early_checklist_requested_at is None and profile.early_checklist_used_at is None


async def test_0030_migration_down_and_up(database_url, engine):
    cfg = alembic_config(database_url)
    columns = text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'user_profiles' AND column_name LIKE 'early_checklist%'"
    )
    try:
        await asyncio.to_thread(command.downgrade, cfg, "0029")
        async with engine.connect() as conn:
            assert await conn.scalar(columns) == 0
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with engine.connect() as conn:
        assert await conn.scalar(columns) == 2
