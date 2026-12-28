"""Перевод часов: чек-лист приходит в выбранное местное время, день не теряется и не удваивается, серия цела."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from natrium.models import UserRewards
from natrium.services.progression_outbox import morning_not_before
from natrium.services.schedule import EVENING, MORNING
from tests.factories import create_user, mark

NEW_YORK, BERLIN = "America/New_York", "Europe/Berlin"
SHIFTS = [
    (NEW_YORK, date(2027, 3, 14)), (NEW_YORK, date(2026, 11, 1)),
    (BERLIN, date(2027, 3, 28)), (BERLIN, date(2026, 10, 25)),
]
DAYS = 3  # накануне, день перевода часов и следующий


@pytest.mark.parametrize(("tz", "shift"), SHIFTS)
@pytest.mark.parametrize(("mode", "at"), [(MORNING, time(3, 0)), (EVENING, time(21, 0))])
async def test_every_day_arrives_at_local_time_across_the_shift(world, tz, shift, mode, at):
    zone, start = ZoneInfo(tz), shift - timedelta(days=1)
    offsets = {datetime.combine(shift + timedelta(days=d), time(12), tzinfo=zone).utcoffset() for d in (-1, 1)}
    assert len(offsets) == 2  # в эти сутки часы действительно переводят
    # Планировщик просыпается за полчаса до выдачи, в её момент, к напоминанию, после него и к дедлайну.
    moments = set()
    for day in (start + timedelta(days=d) for d in range(DAYS + 2)):
        slot = datetime.combine(day, at, tzinfo=zone).astimezone(UTC)
        moments |= {slot + timedelta(minutes=m) for m in (-30, 0, 90, 120, 150)}
        moments.add(datetime.combine(day, time(12) if mode == EVENING else time(0), tzinfo=zone).astimezone(UTC))
    moments = sorted(moments)
    world.clock.set(moments[0])
    uid = await create_user(world, tz=tz, mode=mode, checklist_time=at, start_date=start)
    marked, reminded = set(), {}
    for now in moments:
        before = len(world.sends())
        await world.tick(now)
        for cl in await world.checklists(uid):
            if cl.reminder_state == "sent" and cl.id not in reminded:
                reminded[cl.id] = now
                assert len(world.sends()) > before
            if cl.id not in marked and cl.sent_at is not None and now >= cl.sent_at + timedelta(hours=2, minutes=30):
                marked.add(cl.id)
                for line in await world.lines(cl.id):
                    if line.kind == "daily":
                        assert (await mark(world, uid, line.id, "d")).status == "ok"

    checklists = [cl for cl in await world.checklists(uid) if cl.report_date < start + timedelta(days=DAYS)]
    assert [cl.report_date for cl in checklists] == [start + timedelta(days=d) for d in range(DAYS)]
    for cl in checklists:
        delivery = cl.report_date + timedelta(days=mode == MORNING)
        assert cl.sent_at.astimezone(zone).replace(tzinfo=None) == datetime.combine(delivery, at)
        deadline = datetime.combine(cl.report_date + timedelta(days=1), time(12)) if mode == EVENING else (
            datetime.combine(cl.report_date + timedelta(days=2), time(0)))
        assert cl.deadline_at.astimezone(zone).replace(tzinfo=None) == deadline
        assert cl.completed_at is not None and cl.excused_reason is None
        assert reminded[cl.id] - cl.sent_at == timedelta(hours=2)
    async with world.session_factory() as session:
        rewards = await session.get(UserRewards, uid)
    assert rewards.streak >= DAYS and rewards.freezes >= 1


@pytest.mark.parametrize(("tz", "shift"), SHIFTS)
def test_quiet_hours_end_at_eight_local_on_the_shift_night(tz, shift):
    zone = ZoneInfo(tz)
    for local in (datetime.combine(shift - timedelta(days=1), time(23), tzinfo=zone),
                  datetime.combine(shift, time(4), tzinfo=zone)):
        ready = morning_not_before(local.astimezone(UTC), tz).astimezone(zone)
        assert ready.replace(tzinfo=None) == datetime.combine(shift, time(8))
