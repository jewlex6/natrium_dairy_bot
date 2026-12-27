"""Зачёт дня после сбоя: какие дни выпадают, что это меняет в серии, неделе и на экранах."""

from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetMe, SendMessage
from sqlalchemy import select, update

from natrium.bot.service_monitor import ServiceMonitor
from natrium.models import (
    AccessPeriod, DirectionWeek, ProgramWeek, ServiceOutage, ServiceState, StreakDay, UserRewards,
)
from natrium.services import stats
from natrium.services.admin_students import weekly_results
from natrium.services.progression_messages import render_week_summary
from natrium.services.progression_rules import PrevWeek, WeekInput, evaluate_week
from natrium.services.rewards import display_streak, rebuild_rewards
from natrium.services.schedule import EVENING, MORNING, deadline_for, slot_for
from tests.factories import create_user, db_all, events_of, mark, msk, outbox_of
from tests.telegram import forbidden, net_error, not_sent_error

START = date(2026, 11, 30)  # понедельник
VEG = {"sleep.consistent_schedule": {"frequency": 7}}  # единственный уровень с целью 7
AT = {MORNING: time(8, 30), EVENING: time(21, 0)}
MODES = [MORNING, EVENING]
MINUTE = timedelta(minutes=1)
ALL = tuple(range(7))


def bad_request():
    return TelegramBadRequest(method=None, message="Bad Request: can't parse entities")


class Student:
    """Ученик и его дни по порядку: день i — отчётная дата START + i."""

    def __init__(self, world, uid, mode):
        self.world, self.uid, self.mode = world, uid, mode

    @classmethod
    async def create(cls, world, mode=MORNING, levels=VEG):
        world.clock.set(msk(2026, 11, 30, 7, 0))
        uid = await create_user(
            world, mode=mode, checklist_time=AT[mode], start_date=START, levels=levels, access_days=120)
        return cls(world, uid, mode)

    def date(self, i):
        return START + timedelta(days=i)

    def slot(self, i):
        return slot_for(self.date(i), self.mode, AT[self.mode], "Europe/Moscow")

    def deadline(self, i):
        return deadline_for(self.date(i), self.mode, "Europe/Moscow")

    async def cl(self, i):
        return await self.world.checklist(self.uid, self.date(i))

    async def issue(self, i, *, send=None):
        """Тик в слот; send — ошибка Telegram вместо доставки."""
        if send is not None:
            for _ in range(20):
                self.world.rec.fail_next(SendMessage, send())
        await self.world.tick(self.slot(i))
        self.world.rec._failures.pop(SendMessage, None)

    async def fill(self, i):
        cl = await self.cl(i)
        for line in await self.world.lines(cl.id):
            if line.answer is None:
                await mark(self.world, self.uid, line.id, "e" if line.kind == "weekly_offplan" else "d")

    async def close(self, i):
        await self.world.tick(self.deadline(i))
        return await self.cl(i)

    async def day(self, i, *, filled=False, lost=False):
        """lost — чек-лист не доставлен из-за связи."""
        await self.issue(i, send=not_sent_error if lost else None)
        if filled:
            await self.fill(i)
        return await self.close(i)

    async def rewards(self) -> UserRewards:
        (row,) = await db_all(self.world, UserRewards, UserRewards.user_id == self.uid)
        return row


async def outage(world, started, ended):
    async with world.session_factory() as s:
        s.add(ServiceOutage(started_at=started, ended_at=ended, reason="bot"))
        await s.commit()


async def _excused_messages(world):
    return await outbox_of(world, "excused_days")


# --- строки таблицы правил ----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
async def test_not_delivered_day_is_excused(world, mode):
    st = await Student.create(world, mode)
    await st.day(0, filled=True)
    before = await st.rewards()
    cl = await st.day(1, lost=True)
    after = await st.rewards()
    assert cl.excused_reason == "not_delivered" and cl.closed_at is not None
    assert (after.streak, after.freezes, after.missed_run) == (before.streak, before.freezes, 0) == (1, 1, 0)
    assert [line.answer for line in await world.lines(cl.id)] == ["missed"]
    assert (await db_all(world, StreakDay, StreakDay.checklist_id == cl.id))[0].status == "empty"


@pytest.mark.parametrize("mode", MODES)
async def test_delivered_day_with_hour_outage_is_excused(world, mode):
    st = await Student.create(world, mode)
    await st.issue(0)
    await outage(world, st.slot(0) + MINUTE, st.slot(0) + 61 * MINUTE)
    cl = await st.close(0)
    assert cl.excused_reason == "outage" and (await st.rewards()).freezes == 1


@pytest.mark.parametrize("mode", MODES)
async def test_filled_day_counts_despite_outage(world, mode):
    st = await Student.create(world, mode)
    await st.issue(0)
    await st.fill(0)
    await outage(world, st.slot(0), st.deadline(0))
    cl = await st.close(0)
    assert cl.excused_reason is None and (await st.rewards()).streak == 1
    assert await _excused_messages(world) == []


@pytest.mark.parametrize("mode", MODES)
async def test_blocked_bot_is_an_ordinary_miss(world, mode):
    st = await Student.create(world, mode)
    await st.issue(0, send=forbidden)
    await outage(world, st.slot(0), st.deadline(0))
    cl = await st.close(0)
    assert cl.excused_reason is None and cl.last_error.startswith("unreachable:")
    assert (await st.rewards()).freezes == 0


async def test_blocked_student_stays_blocked_when_nothing_could_be_sent(world):
    st = await Student.create(world)
    await st.day(0, filled=True)
    await st.issue(1, send=forbidden)
    await st.close(1)
    world.clock.set(st.slot(2))
    await world.scheduler.tick(telegram_ok=False)
    assert (await st.close(2)).excused_reason is None


async def test_blocked_after_delivery_is_seen_by_reminder(world):
    st = await Student.create(world)
    await st.issue(0)
    world.rec.fail_next(SendMessage, forbidden())
    await world.tick(st.slot(0) + timedelta(hours=2))
    await outage(world, st.slot(0) + timedelta(hours=3), st.slot(0) + timedelta(hours=9))
    assert (await st.close(0)).excused_reason is None


async def test_bad_request_is_our_fault(world):
    st = await Student.create(world)
    await st.issue(0, send=bad_request)
    assert (await st.close(0)).excused_reason == "not_delivered"


@pytest.mark.parametrize("with_outage,reason", [(False, None), (True, "outage")])
async def test_interrupted_access_is_not_a_failure(world, with_outage, reason):
    st = await Student.create(world)
    await st.issue(0, send=net_error)
    async with world.session_factory() as s:  # доступ прервали и открыли заново
        await s.execute(update(AccessPeriod).values(starts_at=st.slot(0) + MINUTE))
        await s.commit()
    await world.tick(st.slot(0) + 5 * MINUTE)
    assert (await st.cl(0)).last_error == "access interrupted"
    if with_outage:
        await outage(world, st.slot(0) + timedelta(hours=1), st.slot(0) + timedelta(hours=3))
    assert (await st.close(0)).excused_reason == reason


# --- границы простоя ----------------------------------------------------------------------------------


def _h(**kw):
    return timedelta(**kw)


# (название, [(начало от слота, конец от слота или None)], выпал ли день); дедлайн через 15,5 ч после слота
DEADLINE = _h(hours=15, minutes=30)
CASES = [
    ("59 минут", [(_h(hours=1), _h(hours=1, minutes=59))], False),
    ("60 минут", [(_h(hours=1), _h(hours=2))], True),
    ("кончился ровно на дедлайне", [(DEADLINE - _h(minutes=10), DEADLINE)], True),
    ("накрыл дедлайн", [(DEADLINE - _h(minutes=6), DEADLINE + _h(hours=1))], True),
    ("до слота", [(-_h(hours=5), _h())], False),
    ("после дедлайна", [(DEADLINE, DEADLINE + _h(hours=5))], False),
    ("начался до слота, внутри срока 30 минут", [(-_h(hours=2), _h(minutes=30))], False),
    ("два по 30", [(_h(hours=1), _h(hours=1, minutes=30)), (_h(hours=3), _h(hours=3, minutes=30))], True),
    ("два по 29", [(_h(hours=1), _h(hours=1, minutes=29)), (_h(hours=3), _h(hours=3, minutes=29))], False),
    ("открытый", [(DEADLINE - _h(minutes=10), None)], True),
]


@pytest.mark.parametrize("periods,excused", [c[1:] for c in CASES], ids=[c[0] for c in CASES])
async def test_outage_boundaries(world, periods, excused):
    st = await Student.create(world)
    await st.issue(0)
    assert st.deadline(0) - st.slot(0) == DEADLINE
    for start, end in periods:
        await outage(world, st.slot(0) + start, None if end is None else st.slot(0) + end)
    assert ((await st.close(0)).excused_reason == "outage") is excused


# --- сбой моложе 5 минут на дедлайне ------------------------------------------------------------------


async def _state(world, last_ok, failure_at):
    async with world.session_factory() as s:
        s.add(ServiceState(id=1, last_ok_at=last_ok, failure_at=failure_at, failure_reason="telegram"))
        await s.commit()


@pytest.mark.parametrize("last_ok,waits", [(MINUTE, True), (5 * MINUTE, True), (10 * MINUTE, True), (11 * MINUTE, False), (None, False)])
async def test_close_waits_only_for_a_young_failure(world, last_ok, waits):
    st = await Student.create(world)
    await st.issue(0)
    deadline = st.deadline(0)
    await _state(world, None if last_ok is None else deadline - last_ok, deadline)
    assert ((await st.close(0)).closed_at is None) is waits
    await world.tick(deadline + 11 * MINUTE)  # ожидание не бесконечно
    assert (await st.cl(0)).closed_at is not None


def _monitor(world):
    return ServiceMonitor(world.bot, world.session_factory, world.clock, world.scheduler)


@pytest.mark.parametrize("minutes,reason", [(3, None), (20, "outage")])
async def test_failure_at_deadline_with_real_monitor(world, minutes, reason):
    st = await Student.create(world)
    await st.issue(0)
    monitor = _monitor(world)
    start = st.deadline(0) - MINUTE
    world.clock.set(start - MINUTE)
    await monitor.tick()
    for step in range(minutes):
        world.clock.set(start + step * MINUTE)
        world.rec.fail_next(GetMe, not_sent_error())
        await monitor.tick()
        if step == 2:
            assert (await st.cl(0)).closed_at is None  # дедлайн прошёл, но исход сбоя ещё не известен
    for extra in range(2):
        world.clock.set(start + (minutes + extra) * MINUTE)
        await monitor.tick()
    cl = await st.cl(0)
    assert cl.closed_at is not None and cl.excused_reason == reason


async def test_slow_probe_near_the_threshold_does_not_lose_the_day(world):
    """Проба начата до порога простоя, а закрытие идёт уже после него: журнал ещё пуст, закрывать рано."""
    st = await Student.create(world)
    await st.issue(0)
    healthy = st.deadline(0) - 4 * MINUTE
    world.clock.set(healthy)
    await _monitor(world).tick()

    async def hang(**_):
        world.clock.advance(seconds=10)
        raise OSError

    monitor = ServiceMonitor(SimpleNamespace(get_me=hang), world.session_factory, world.clock, world.scheduler)
    for seconds in (255, 295):
        world.clock.set(healthy + timedelta(seconds=seconds))
        await monitor.tick()
        assert (await st.cl(0)).closed_at is None
    world.clock.set(healthy + timedelta(seconds=335))
    await monitor.tick()
    assert (await st.cl(0)).excused_reason == "outage"


# --- серия, gap и пересборка --------------------------------------------------------------------------


async def test_excused_days_keep_streak_honest_run_and_display(world):
    st = await Student.create(world)
    for i in range(3):
        await st.day(i, filled=True)
    before = await st.rewards()
    for i in (3, 4):
        await st.day(i, lost=True)
    r = await st.rewards()
    assert (r.streak, r.freezes, r.honest_run, r.filled_run, r.missed_run) == (
        before.streak, before.freezes, before.honest_run, before.filled_run, 0)
    async with world.session_factory() as s:
        assert await display_streak(s, st.uid) == 3
    await st.day(5, filled=True)
    assert (await st.rewards()).streak == 4


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("with_outage", [True, False])
async def test_dates_lost_to_outage_do_not_count_as_break(world, mode, with_outage):
    st = await Student.create(world, mode)
    for i in range(2):
        await st.day(i, filled=True)
    if with_outage:
        await outage(world, st.slot(2) - MINUTE, st.deadline(5) + MINUTE)
    world.clock.set(st.deadline(5) + 2 * MINUTE)
    await st.day(6, filled=True)
    assert [c.report_date for c in await world.checklists(st.uid)][-2:] == [st.date(1), st.date(6)]
    r = await st.rewards()
    assert r.streak == 3
    assert (r.filled_run, r.comeback_armed) == ((3, False) if with_outage else (1, True))


async def test_dates_without_access_still_count_during_outage(world):
    st = await Student.create(world)
    for i in range(2):
        await st.day(i, filled=True)
    async with world.session_factory() as s:
        period = await s.scalar(select(AccessPeriod))
        period.ends_at = st.slot(2) - MINUTE
        s.add(AccessPeriod(user_id=st.uid, starts_at=st.slot(6) - MINUTE, ends_at=None))
        await s.commit()
    await outage(world, st.slot(2), st.deadline(5))
    await st.day(6, filled=True)
    r = await st.rewards()
    assert r.comeback_armed and r.filled_run == 1


async def test_rebuild_changes_nothing_after_excused_days_and_weeks(world):
    st = await Student.create(world)
    for i in range(14):
        await st.day(i, filled=i in (0, 1, 2, 3, 4, 5), lost=i in (6, 7))
    assert [(await st.cl(i)).excused_reason for i in (6, 7)] == ["not_delivered"] * 2
    weeks = await db_all(world, ProgramWeek, order=ProgramWeek.program_week)
    assert [w.excused_days for w in weeks] == [1, 1] and [w.days for w in weeks] == [7, 7]

    async def snapshot():
        r = await st.rewards()
        days = await db_all(world, StreakDay, order=StreakDay.program_day_index)
        return (r.streak, r.freezes, r.points, r.best_streak, r.missed_run, r.filled_run, r.honest_run,
                [(d.status, d.streak_after) for d in days])

    before = await snapshot()
    for _ in range(2):
        async with world.session_factory() as s:
            await rebuild_rewards(s, st.uid, world.clock.now())
            await s.commit()
    assert await snapshot() == before


# --- неделя -------------------------------------------------------------------------------------------


def _week(done, days, per_week=7, target=None, **kw):
    kw.setdefault("plan_b", False)
    kw.setdefault("accelerated", False)
    return evaluate_week(WeekInput(
        per_week=per_week, target=per_week if target is None else target, already_checkpointed=False,
        done=done, days=days, min_start=2, **kw))


@pytest.mark.parametrize("per_week,days,done,success", [
    (7, 7, 6, False), (7, 6, 6, True), (7, 6, 5, False), (7, 1, 1, True), (7, 1, 0, False), (7, 0, 0, None),
    (7, 0, 7, True), (3, 7, 2, False), (3, 6, 2, False), (3, 1, 1, True), (3, 0, 2, None), (3, 0, 3, True),
])
def test_goal_is_reduced_to_counted_days(per_week, days, done, success):
    assert _week(done, days, per_week).success is success


def test_low_week_is_measured_by_reduced_goal():
    prev = PrevWeek(per_week=7, low_streak=1)
    assert _week(1, 2, prev=prev).offer is None  # половина от двух оставшихся дней — не низкая неделя
    assert _week(1, 7, prev=prev).offer.kind == "low_performance"
    options = _week(0, 2, prev=prev).offer.options
    assert "f:6" in options  # частоты предлагаются по обычной цели, а не по уменьшенной


def test_neutral_week_keeps_series_and_gives_nothing():
    prev = PrevWeek(per_week=7, streak=1, low_streak=1, plan_b_streak=0)
    result = _week(0, 0, prev=prev, accelerated=True)
    assert (result.success, result.outcome, result.offer, result.drop_accelerated) == (None, "excused", None, False)
    assert (result.streak, result.low_streak) == (1, 1)
    again = _week(7, 7, prev=PrevWeek(7, False, result.streak, result.low_streak))
    assert again.checkpoint  # чек-поинт второй недели через нейтральную
    plan_b = _week(0, 0, per_week=3, plan_b=True, prev=PrevWeek(3, True, plan_b_streak=1))
    assert (plan_b.plan_b_streak, plan_b.offer) == (1, None)


def test_frequency_and_checkpoint_rules_use_usual_goal():
    prev = PrevWeek(per_week=4, streak=1)
    result = _week(1, 1, per_week=4, target=7, prev=prev)
    assert result.outcome == "raise_frequency" and result.offer.options == ("f:5", "f:6", "stay")
    assert _week(1, 1, per_week=7, accelerated=True).checkpoint
    assert _week(0, 1, per_week=7, accelerated=True).outcome == "accelerated_failed"


async def _play(st, filled, lost):
    for i in range(7):
        await st.day(i, filled=i in filled, lost=i in lost)
    (week,) = await db_all(st.world, ProgramWeek)
    (row,) = await db_all(st.world, DirectionWeek, DirectionWeek.program_week == 1)
    return week, row


@pytest.mark.parametrize("lost,filled,success,perfect", [
    ((), ALL, True, True), ((), ALL[1:], False, False), ((0,), ALL[1:], True, True), ((6,), ALL[:6], True, True),
    (ALL[1:], (0,), True, True), (ALL[1:], (), False, False), (ALL, (), None, False),
])
async def test_week_with_excused_days(world, lost, filled, success, perfect):
    st = await Student.create(world)
    week, row = await _play(st, filled, lost)
    assert week.excused_days == len(lost) and week.days == 7
    assert row.success is success and row.per_week == 7
    assert bool(await events_of(world, "perfect_week")) is perfect
    (summary,) = await outbox_of(world, "week_summary")
    assert f"{len(filled)} из {7 - len(lost)}" in summary.body
    assert ("не учтено дней" in summary.body) is bool(lost)
    if lost and success is not None:
        assert f"{row.done} из {min(7, 7 - len(lost))}" in summary.body
    if success is None:
        assert row.outcome == "excused" and "не оценивается" in summary.body and "➖" in summary.body


async def test_dates_without_checklist_do_not_spoil_perfect_week(world):
    """Бот лежал двое суток: чек-листов за эти даты нет, неделя набирает семь выданных и остаётся идеальной."""
    st = await Student.create(world)
    for i in (0, 1, 2):
        await st.day(i, filled=True)
    await outage(world, st.slot(3) - MINUTE, st.slot(5) - MINUTE)
    for i in range(5, 9):
        assert not await events_of(world, "perfect_week")
        await st.day(i, filled=True)
    (week,) = await db_all(world, ProgramWeek)
    assert (week.days, week.completed_days, week.excused_days) == (7, 7, 0)
    assert week.last_report_date - week.first_report_date == timedelta(days=8)
    assert await events_of(world, "perfect_week") and (await st.rewards()).streak == 7


async def test_old_summary_without_excused_days_is_rendered(world):
    st = await Student.create(world)
    week, _ = await _play(st, ALL, ())
    data = {k: v for k, v in week.summary.items() if k != "excused_days"}
    data["directions"] = [{k: v for k, v in d.items() if k != "goal"} for d in data["directions"]]
    async with world.session_factory() as s:
        body, _ = await render_week_summary(s, st.uid, data)
    assert "7 из 7" in body and "не учтено" not in body


# --- сообщение ученику --------------------------------------------------------------------------------


async def test_one_message_for_several_days_while_unsent(world):
    st = await Student.create(world)
    await st.day(0, filled=True)
    for i in (1, 2):
        await st.issue(i, send=not_sent_error)
    for _ in range(100):
        world.rec.fail_next(SendMessage, not_sent_error())
    for i in (1, 2):
        await st.close(i)
    world.rec._failures.clear()
    (message,) = await _excused_messages(world)
    assert message.state == "pending"
    assert message.body == ("Из-за сбоя бота дни 1 декабря, 2 декабря не засчитаны как пропуск. "
                            "Серия и заморозки на месте.")
    await world.tick(st.deadline(2) + timedelta(hours=9))
    assert sum("не засчитаны как пропуск" in m.text for m in world.rec.timeline) == 1


async def test_message_without_series_waits_for_morning_and_is_not_repeated(world):
    st = await Student.create(world)
    await st.day(0, lost=True)  # дедлайн в 00:00: ночь
    (message,) = await _excused_messages(world)
    assert message.body == "Из-за сбоя бота день 30 ноября не засчитан как пропуск."
    assert message.not_before == msk(2026, 12, 2, 8, 0)
    await world.tick(st.deadline(0) + MINUTE)
    assert len(await _excused_messages(world)) == 1
    await world.tick(msk(2026, 12, 2, 8, 0))
    await st.day(2, lost=True)
    assert len(await _excused_messages(world)) == 2  # прежнее уже ушло


# --- экраны -------------------------------------------------------------------------------------------


async def test_screens_show_day_as_neutral(world):
    st = await Student.create(world)
    await st.issue(0)
    await outage(world, st.slot(0), st.deadline(0))
    await st.close(0)
    assert "не засчитан как пропуск" in world.rec.screen()[0].text  # закрытый чек-лист в чате
    async with world.session_factory() as s:
        month = await stats.month_calendar(s, st.uid, 2026, 11, world.clock.now())
        (cell,) = [c for w in month.weeks for c in w if c.day == START]
        assert (cell.symbol, cell.excused) == (stats.CAL_NONE, True)
        assert dict(await stats.week_strip(s, st.uid, START + timedelta(days=2)))[START] == "off"
        user = await stats.user_stats(s, st.uid, world.clock.now())
        assert (user.w7.closed_days, user.w7.valid_days) == (1, 0)
        _, (week,) = await weekly_results(s, st.uid, 1, [])
        assert week.excused == (START,) and week.days_total == 6


async def test_without_outages_nothing_changes(world):
    st = await Student.create(world)
    await st.day(0, filled=True)
    cl = await st.day(1)
    r = await st.rewards()
    assert cl.excused_reason is None and (r.streak, r.freezes, r.missed_run) == (1, 0, 1)
    assert await _excused_messages(world) == []
    assert "не засчитан" not in world.rec.screen()[-1].text


# --- сценарии стенда: сбой отправки и простой процесса -------------------------------------------------


async def _five_minutes_of_failures(world, start):
    for sec in range(0, 301, 30):
        for _ in range(10):
            world.rec.fail_next(SendMessage, net_error())
        await world.tick(start + timedelta(seconds=sec))
        world.rec._failures.clear()


async def test_five_minute_failure_checklist_arrives_and_is_filled(world):
    st = await Student.create(world)
    await st.day(0, filled=True)
    await _five_minutes_of_failures(world, st.slot(1))
    for minutes in range(6, 120, 5):
        await world.tick(st.slot(1) + minutes * MINUTE)
    assert (await st.cl(1)).delivery_state == "sent"
    await st.fill(1)
    cl = await st.close(1)
    assert cl.excused_reason is None and (await st.rewards()).streak == 2


async def test_failure_until_deadline_keeps_series(world):
    st = await Student.create(world)
    await st.day(0, filled=True)
    moment = st.slot(1)
    while moment < st.deadline(1):
        for _ in range(3):
            world.rec.fail_next(SendMessage, net_error())
        await world.tick(moment)
        world.rec._failures.clear()
        moment += timedelta(minutes=30)
    cl = await st.close(1)
    r = await st.rewards()
    assert cl.excused_reason == "not_delivered" and (r.streak, r.freezes, r.missed_run) == (1, 1, 0)


@pytest.mark.parametrize("days", [1, 2, 3, 7])
async def test_process_downtime_keeps_series(world, days):
    st = await Student.create(world)
    for i in range(3):
        await st.day(i, filled=True)
    await st.issue(3)
    before = await st.rewards()
    monitor = _monitor(world)
    world.clock.set(st.slot(3) + MINUTE)
    await monitor.tick()  # последний исправный проход перед тем, как процесс встал
    back = st.slot(3) + timedelta(days=days, hours=1)
    for extra in range(3):
        world.clock.set(back + extra * MINUTE)
        await monitor.tick()
    r = await st.rewards()
    assert (await st.cl(3)).excused_reason == "outage"
    assert (r.streak, r.freezes, r.points, r.missed_run) == (before.streak, before.freezes, before.points, 0)
    assert len(await _excused_messages(world)) == 1
