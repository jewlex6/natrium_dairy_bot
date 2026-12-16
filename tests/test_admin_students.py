"""Админка, фаза A: список учеников, карточка (неделя, последняя отметка, недельные итоги, пагинация), демо-метка."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from natrium.models import ChecklistLine, DirectionWeek, TelegramUser
from natrium.services.access import grant_access
from natrium.services.admin_queries import student_card_data
from natrium.services.admin_students import StudentNotFound, access_log, list_students, set_demo_flag
from natrium.services.admins import create_admin
from natrium.services.assignments import week_target
from natrium.services.checklists import week_done_counts
from natrium.services.stats import display_week, user_stats
from natrium.services.users import TelegramIdentity, register_user
from natrium.services.week_summary import build_week_summary_data
from tests.test_progression import play, setup

PEOPLE = [  # telegram_id, имя, фамилия, username, доступ
    (1001, "Аня", None, "anya", "active"),
    (1002, "Боря", None, "borya", "expired"),
    (1003, "Вера", None, "vera", "none"),
    (1004, "Глеб", "Иванов", "gleb_i", "none"),
]


async def people(session_factory, clock):
    async with session_factory() as s:
        ids = {}
        for tg, first, last, uname, state in PEOPLE:
            user, _ = await register_user(
                s, TelegramIdentity(telegram_id=tg, first_name=first, last_name=last, username=uname),
                now=clock.now(), default_timezone="Europe/Moscow")
            ids[tg] = user.id
            if state == "active":
                await grant_access(s, user_id=user.id, request_key=f"key-{tg}".ljust(20, "x"), now=clock.now())
            elif state == "expired":
                await grant_access(s, user_id=user.id, request_key=f"key-{tg}".ljust(20, "x"),
                                   now=clock.now() - timedelta(days=60))
        await s.commit()
    return ids


async def names(session_factory, clock, **kw):
    async with session_factory() as s:
        found = await list_students(s, clock.now(), **kw)
    return [r.user.first_name for r in found.rows], found


async def test_search_by_name_username_and_telegram_id(session_factory, clock):
    await people(session_factory, clock)
    assert (await names(session_factory, clock, q="Аня"))[0] == ["Аня"]
    assert (await names(session_factory, clock, q="@borya"))[0] == ["Боря"]
    assert (await names(session_factory, clock, q="vera"))[0] == ["Вера"]
    assert (await names(session_factory, clock, q="1003"))[0] == ["Вера"]
    assert (await names(session_factory, clock, q="Глеб Иванов"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="иванов"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="gleb_i"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="gleb%i"))[0] == []  # % и _ — не шаблоны
    assert (await names(session_factory, clock, q="1"))[1].total == 0  # ID — только точное совпадение
    assert (await names(session_factory, clock, q="nobody"))[0] == []


async def test_access_filters_and_rows(session_factory, clock):
    await people(session_factory, clock)
    assert (await names(session_factory, clock, access="active"))[0] == ["Аня"]
    assert (await names(session_factory, clock, access="expired"))[0] == ["Боря"]
    assert (await names(session_factory, clock, access="none"))[0] == ["Глеб", "Вера"]
    assert (await names(session_factory, clock, access="bogus"))[1].total == 4
    assert (await names(session_factory, clock, access="all", q="ане"))[1].total == 0
    # фильтр сочетается с поиском
    assert (await names(session_factory, clock, access="none", q="Вера"))[0] == ["Вера"]
    _, found = await names(session_factory, clock)
    by = {r.user.first_name: r for r in found.rows}
    assert by["Аня"].access.state == "active" and by["Аня"].access.ends_at == clock.now() + timedelta(days=28)
    assert by["Боря"].access.state == "expired" and by["Вера"].access.state == "none"
    assert by["Вера"].access.ends_at is None and by["Вера"].last_answer_at is None
    assert all(r.week == 1 and r.is_demo is False for r in found.rows)


async def test_pagination_clamps_page(session_factory, clock):
    await people(session_factory, clock)
    first, found = await names(session_factory, clock, page=1, page_size=3)
    assert (found.total, found.pages, len(first)) == (4, 2, 3)
    second, found = await names(session_factory, clock, page=2, page_size=3)
    assert len(second) == 1 and not set(first) & set(second)
    last, found = await names(session_factory, clock, page=99, page_size=3)
    assert last == second and found.page == 2
    assert (await names(session_factory, clock, page=-5, page_size=3))[0] == first


async def test_row_week_and_last_answer_ignore_system_missed(world):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 3})  # три отметки ученика, остальные строки закрыл бот как missed
    async with world.session_factory() as s:
        user_max = await s.scalar(select(func.max(ChecklistLine.answered_at)).where(ChecklistLine.answered_by == "user"))
        any_max = await s.scalar(select(func.max(ChecklistLine.answered_at)))
        week = await display_week(s, uid)
        found = await list_students(s, world.clock.now())
    assert any_max > user_max  # системные «missed» позже последней отметки ученика
    (row,) = found.rows
    assert row.last_answer_at == user_max and row.week == week == 2


async def test_card_weeks_current_week_and_percentages(world):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 6, "sleep": 5, "activity": 3})
    await play(world, uid, 2, {"nutrition": 7, "sleep": 2}, close=False, days=3)
    async with world.session_factory() as s:
        card = await student_card_data(s, uid, world.clock.now())
        counts = await week_done_counts(s, uid, card.week)
        dws = {(d.program_week, d.direction_code): d for d in (await s.scalars(select(DirectionWeek))).all()}
        summary = await build_week_summary_data(s, uid, 1)
    assert [d.code for d in card.week_directions] == ["nutrition", "sleep", "activity"]
    assert (card.week, card.stage, card.stage_title) == (2, 1, "Фундамент")
    assert [r.week for r in card.weekly_results] == [2, 1]
    current, closed = card.weekly_results
    assert current.current and not closed.current
    # закрытая неделя: те же числа, что в итоге недели, ушедшем ученику
    sent = {d["code"]: d for d in summary["directions"]}
    for cell, info in zip(closed.cells, card.week_directions):
        dw = dws[(1, info.code)]
        assert cell is not None and not cell.current
        assert (cell.done, cell.per_week, cell.target, cell.success) == (dw.done, dw.per_week, dw.target, dw.success)
        assert (cell.done, cell.per_week, cell.level_title) == (sent[info.code]["done"], sent[info.code]["per_week"],
                                                                sent[info.code]["level_title"])
    assert [c.done for c in closed.cells] == [6, 5, 3]
    # текущая неделя: как «Мои задания» — week_done_counts из week_target активных назначений
    for cell, a in zip(current.cells, sorted(card.assignments, key=lambda a: ["nutrition", "sleep", "activity"].index(
            a.direction_code))):
        assert cell.current and cell.success is None
        assert (cell.done, cell.per_week) == (counts.get(a.id, 0), week_target(a))
    assert [c.done for c in current.cells] == [3, 2, 0]
    assert (closed.days_issued, closed.days_completed, closed.days_total) == (7, summary["completed_days"], 7)
    assert current.days_issued == 3 and current.days_completed == 0
    # проценты — те же user_stats, что в боте
    async with world.session_factory() as s:
        assert card.stats == await user_stats(s, uid, world.clock.now())
    assert card.stats.w28.valid_days > 0 and card.stats.w7.filled_days > 0


async def test_card_last_answer_checklist_pages_and_weeks_clamp(world):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 2})
    await play(world, uid, 2, {})
    await play(world, uid, 3, {}, close=False, days=3)  # 17 чек-листов
    async with world.session_factory() as s:
        user_max = await s.scalar(select(func.max(ChecklistLine.answered_at)).where(ChecklistLine.answered_by == "user"))
        first = await student_card_data(s, uid, world.clock.now())
        second = await student_card_data(s, uid, world.clock.now(), checklist_offset=14)
        beyond = await student_card_data(s, uid, world.clock.now(), checklist_offset=500)
        negative = await student_card_data(s, uid, world.clock.now(), checklist_offset=-3)
        tiny = await student_card_data(s, uid, world.clock.now(), weeks=0)
        huge = await student_card_data(s, uid, world.clock.now(), weeks=10_000)
    assert first.last_answer_at == user_max
    assert (len(first.checklists), first.checklists_total, first.checklist_offset) == (14, 17, 0)
    assert (len(second.checklists), second.checklist_offset) == (3, 14)
    assert (len(beyond.checklists), beyond.checklist_offset) == (3, 14)
    assert negative.checklist_offset == 0 and len(negative.checklists) == 14
    seen = [c.checklist.id for c in first.checklists] + [c.checklist.id for c in second.checklists]
    assert len(set(seen)) == 17
    assert [r.week for r in tiny.weekly_results] == [3] and len(huge.weekly_results) == 3


async def test_card_without_history_has_current_week_cells_only(world):
    uid = await setup(world, None, onboarded=False)
    async with world.session_factory() as s:
        card = await student_card_data(s, uid, world.clock.now())
    assert card.checklists == [] and card.checklists_total == 0 and card.last_answer_at is None
    (week,) = card.weekly_results
    assert week.week == 1 and week.current and [c.done for c in week.cells] == [0, 0, 0]
    assert (week.days_issued, week.days_completed) == (0, 0)


async def test_access_log_shows_admin_name_kind_days_and_system(world):
    now = world.clock.now()
    uid = await setup(world, {}, access_days=None)
    async with world.session_factory() as s:
        admin = await create_admin(s, "anton", "correct horse battery")
        await grant_access(s, user_id=uid, request_key="admin-grant-key-0001", now=now, days=28, admin_id=admin.id)
        await grant_access(s, user_id=uid, request_key="cli-extend-key-00001", now=now + timedelta(days=1), days=7)
        await s.commit()
    async with world.session_factory() as s:
        log = await access_log(s, uid)
        card = await student_card_data(s, uid, now)
    assert [(r.kind, r.days, r.admin_username) for r in log] == [("extend", 7, None), ("grant", 28, "anton")]
    assert log[1].starts_at == now and log[1].ends_at == now + timedelta(days=28)
    assert log[0].starts_at == log[1].ends_at and log[0].created_at == now + timedelta(days=1)
    assert card.access_log == log and len(card.access_periods) == 2


async def test_demo_flag_is_explicit_idempotent_and_requires_user(session_factory, clock):
    ids = await people(session_factory, clock)
    uid = ids[1001]
    for value in (True, True, False, False):
        async with session_factory() as s:
            assert await set_demo_flag(s, uid, value) is value
            await s.commit()
        async with session_factory() as s:
            assert (await s.get(TelegramUser, uid)).is_demo is value
    async with session_factory() as s:
        await set_demo_flag(s, uid, True)
        await s.commit()
        found = await list_students(s, clock.now(), q="Аня")
        assert found.rows[0].is_demo is True
        with pytest.raises(StudentNotFound):
            await set_demo_flag(s, 987654, True)
