"""Админка: три вкладки людей и поиск, данные профиля (неделя, недельные итоги, пагинация, история доступа), демо-метка."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from natrium.models import ChecklistLine, DirectionWeek, TelegramUser
from natrium.services.access import open_period
from natrium.services.admin_queries import student_card_data
from natrium.services.admin_students import StudentNotFound, list_people, locate_person, set_demo_flag
from natrium.services.admins import create_admin
from natrium.services.assignments import week_target
from natrium.services.checklists import week_done_counts
from natrium.services.stats import display_week, user_stats
from natrium.services.users import TelegramIdentity, register_user
from natrium.services.students import make_student, remove_student
from natrium.services.week_summary import build_week_summary_data
from tests.test_progression import play, setup

PEOPLE = [  # telegram_id, имя, фамилия, username, доступ
    (1001, "Аня", None, "anya", "active"),
    (1002, "Боря", None, "borya", "expired"),
    (1003, "Вера", None, "vera", "none"),
    (1004, "Глеб", "Иванов", "gleb_i", "removed"),
]


async def people(session_factory, clock):
    now = clock.now()
    async with session_factory() as s:
        ids = {}
        for tg, first, last, uname, state in PEOPLE:
            user, _ = await register_user(
                s, TelegramIdentity(telegram_id=tg, first_name=first, last_name=last, username=uname),
                now=now, default_timezone="Europe/Moscow")
            ids[tg] = user.id
            if state == "active":
                await open_period(s, user.id, starts_at=now, ends_at=now + timedelta(days=10))
            elif state == "expired":
                await open_period(s, user.id, starts_at=now - timedelta(days=60), ends_at=now - timedelta(days=32))
            elif state == "removed":
                period = await open_period(s, user.id, starts_at=now - timedelta(days=5))
                period.ends_at = period.removed_at = now - timedelta(days=1)
        await s.commit()
    return ids


async def names(session_factory, clock, **kw):
    async with session_factory() as s:
        found = await list_people(s, clock.now(), **kw)
    return [r.user.first_name for r in found.rows], found


async def test_search_by_name_username_and_telegram_id(session_factory, clock):
    await people(session_factory, clock)
    assert (await names(session_factory, clock, tab="students", q="Аня"))[0] == ["Аня"]
    assert (await names(session_factory, clock, tab="expired", q="@borya"))[0] == ["Боря"]
    assert (await names(session_factory, clock, q="vera"))[0] == ["Вера"]
    assert (await names(session_factory, clock, q="1003"))[0] == ["Вера"]
    assert (await names(session_factory, clock, q="Глеб Иванов"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="иванов"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="gleb_i"))[0] == ["Глеб"]
    assert (await names(session_factory, clock, q="gleb%i"))[0] == []  # % и _ — не шаблоны
    assert (await names(session_factory, clock, q="1"))[1].total == 0  # ID — только точное совпадение


async def test_tabs_counters_and_rows(session_factory, clock):
    await people(session_factory, clock)
    users, found = await names(session_factory, clock)
    assert sorted(users) == ["Вера", "Глеб"]  # не был учеником и убран вручную
    assert found.counts == {"users": 2, "students": 1, "expired": 1}
    assert (await names(session_factory, clock, tab="students"))[0] == ["Аня"]
    assert (await names(session_factory, clock, tab="expired"))[0] == ["Боря"]
    assert (await names(session_factory, clock, tab="bogus"))[1].tab == "users"
    # счётчики учитывают поиск
    assert (await names(session_factory, clock, q="Боря"))[1].counts == {"users": 0, "students": 0, "expired": 1}
    by = {r.user.first_name: r for r in found.rows}
    assert by["Глеб"].state == "removed" and by["Вера"].state == "none" and by["Вера"].ends_at is None
    (anya,) = (await names(session_factory, clock, tab="students"))[1].rows
    assert anya.ends_at == clock.now() + timedelta(days=10) and not anya.is_demo and not anya.has_progress


async def test_pagination_clamps_page_and_locates_person(session_factory, clock):
    ids = await people(session_factory, clock)
    first, found = await names(session_factory, clock, page=1, page_size=1)
    assert (found.total, found.pages, len(first)) == (2, 2, 1)
    second, _ = await names(session_factory, clock, page=2, page_size=1)
    last, found = await names(session_factory, clock, page=99, page_size=1)
    assert last == second != first and found.page == 2
    assert (await names(session_factory, clock, page=-5, page_size=1))[0] == first
    async with session_factory() as s:
        assert await locate_person(s, clock.now(), ids[1001]) == ("students", 1, "")
        assert await locate_person(s, clock.now(), ids[1002], q="bor") == ("expired", 1, "bor")
        assert await locate_person(s, clock.now(), ids[1002], q="vera") == ("expired", 1, "")  # поиск не подходит
        places = {(await locate_person(s, clock.now(), ids[tg], page_size=1))[1] for tg in (1003, 1004)}
        assert places == {1, 2}
        assert await locate_person(s, clock.now(), 987654) is None


async def test_progress_flag_appears_after_first_checklist(world):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 3})
    async with world.session_factory() as s:
        user_max = await s.scalar(select(func.max(ChecklistLine.answered_at)).where(ChecklistLine.answered_by == "user"))
        any_max = await s.scalar(select(func.max(ChecklistLine.answered_at)))
        found = await list_people(s, world.clock.now(), tab="students")
        card = await student_card_data(s, uid, world.clock.now())
    assert any_max > user_max  # системные «missed» позже последней отметки ученика
    assert found.rows[0].has_progress and card.last_answer_at == user_max
    async with world.session_factory() as s:
        assert card.week == await display_week(s, uid) == 2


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


async def test_access_history_shows_who_gave_and_removed(world, settings):
    now = world.clock.now()
    uid = await setup(world, {}, access_days=None)
    async with world.session_factory() as s:
        admin = await create_admin(s, "anton", "correct horse battery")
        await make_student(s, uid, now=now, ends_at=None, admin_id=admin.id, settings=settings)
        await remove_student(s, uid, now=now + timedelta(days=1), admin_id=admin.id, settings=settings)
        await make_student(s, uid, now=now + timedelta(days=2), ends_at=None, admin_id=None, settings=settings)
        await s.commit()
    async with world.session_factory() as s:
        card = await student_card_data(s, uid, now + timedelta(days=2))
    newest, oldest = card.access_log
    assert (newest.granted_by, newest.removed_by, newest.period.ends_at) == (None, None, None)
    assert (oldest.granted_by, oldest.removed_by) == ("anton", "anton")
    assert oldest.period.removed_at == now + timedelta(days=1)
    assert card.access.state == "active"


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
        found = await list_people(s, clock.now(), tab="students", q="Аня")
        assert found.rows[0].is_demo is True
        with pytest.raises(StudentNotFound):
            await set_demo_flag(s, 987654, True)
