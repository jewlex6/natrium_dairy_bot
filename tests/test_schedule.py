"""Чистые функции расписания (спецификация 10.1): без БД."""

from datetime import date, time, timedelta

import pytest

from natrium.services.schedule import (
    EVENING,
    MORNING,
    deadline_for,
    first_report_date,
    parse_time,
    plan_next,
    reminder_action,
    reminder_due_at,
    slot_for,
    time_allowed,
    valid_timezone,
)
from tests.factories import msk

NSK = "Asia/Novosibirsk"


def test_slots_and_deadlines_both_modes():
    r = date(2026, 11, 11)  # среда
    assert slot_for(r, EVENING, time(21, 0), "Europe/Moscow") == msk(2026, 11, 11, 21, 0)
    assert deadline_for(r, EVENING, "Europe/Moscow") == msk(2026, 11, 12, 12, 0)
    assert slot_for(r, MORNING, time(8, 30), "Europe/Moscow") == msk(2026, 11, 12, 8, 30)
    assert deadline_for(r, MORNING, "Europe/Moscow") == msk(2026, 11, 13, 0, 0)


def test_other_timezone():
    r = date(2026, 11, 11)
    slot = slot_for(r, EVENING, time(20, 0), NSK)
    assert slot == msk(2026, 11, 11, 20, 0, tz=NSK) and slot.hour == 13  # UTC+7
    assert deadline_for(r, MORNING, NSK) == msk(2026, 11, 13, 0, 0, tz=NSK)


@pytest.mark.parametrize("mode,raw,ok", [
    (EVENING, "11:59", False), (EVENING, "12:00", True), (EVENING, "23:59", True),
    (MORNING, "2:59", False), (MORNING, "3:00", True), (MORNING, "13:59", True), (MORNING, "14:00", False),
])
def test_time_ranges(mode, raw, ok):
    assert time_allowed(mode, parse_time(raw)) is ok


@pytest.mark.parametrize("raw,expected", [
    ("8:30", time(8, 30)), ("08:30", time(8, 30)), ("8.30", time(8, 30)), ("8 30", time(8, 30)),
    ("21", time(21, 0)), (" 7:05 ", time(7, 5)), ("25", None), ("8:75", None), ("утро", None), ("", None),
    ("8:5", None),
])
def test_parse_time(raw, expected):
    assert parse_time(raw) == expected


def test_valid_timezone():
    assert valid_timezone("Europe/Moscow") and valid_timezone(NSK)
    assert not valid_timezone("Mars/Base") and not valid_timezone("")


def test_first_report_date_sixty_minute_rule():
    # утренний режим 8:30: «сегодняшний» слот — чек-лист за вчера
    assert first_report_date(msk(2026, 12, 8, 7, 30), MORNING, time(8, 30), "Europe/Moscow") == date(2026, 12, 7)
    assert first_report_date(msk(2026, 12, 8, 7, 31), MORNING, time(8, 30), "Europe/Moscow") == date(2026, 12, 8)
    # вечерний 21:00: ровно 60 минут — сегодня, 59 — завтра
    assert first_report_date(msk(2026, 12, 8, 20, 0), EVENING, time(21, 0), "Europe/Moscow") == date(2026, 12, 8)
    assert first_report_date(msk(2026, 12, 8, 20, 1), EVENING, time(21, 0), "Europe/Moscow") == date(2026, 12, 9)
    # поздно вечером следующий слот — завтра
    assert first_report_date(msk(2026, 12, 8, 23, 0), EVENING, time(21, 0), "Europe/Moscow") == date(2026, 12, 9)


def test_first_report_date_uses_local_day_of_timezone():
    # 20 ноября 18:30 UTC = 21 ноября 01:30 в Новосибирске
    from datetime import UTC, datetime

    now = datetime(2026, 11, 20, 18, 30, tzinfo=UTC)
    assert first_report_date(now, EVENING, time(20, 0), NSK) == date(2026, 11, 21)


def test_reminder_rules():
    tz = "Europe/Moscow"
    deadline = deadline_for(date(2026, 11, 11), EVENING, tz)
    sent = msk(2026, 11, 11, 20, 59)
    assert reminder_due_at(sent, tz) == msk(2026, 11, 11, 22, 59)
    assert reminder_action(sent, tz, deadline, msk(2026, 11, 11, 22, 58)) == "wait"
    assert reminder_action(sent, tz, deadline, msk(2026, 11, 11, 22, 59)) == "send"
    assert reminder_action(sent, tz, deadline, msk(2026, 11, 11, 23, 0)) == "send"
    assert reminder_action(sent, tz, deadline, msk(2026, 11, 11, 23, 0, 1)) == "skip"  # опоздали за 23:00
    late = msk(2026, 11, 11, 21, 1)
    assert reminder_due_at(late, tz) is None
    assert reminder_action(late, tz, deadline, msk(2026, 11, 11, 23, 1)) == "skip"
    # дедлайн наступил раньше напоминания
    assert reminder_action(sent, tz, msk(2026, 11, 11, 22, 0), msk(2026, 11, 11, 22, 59)) == "skip"
    # другой пояс: 23:00 считается по поясу чек-листа
    sent_nsk = msk(2026, 11, 11, 20, 30, tz=NSK)
    assert reminder_due_at(sent_nsk, NSK) == msk(2026, 11, 11, 22, 30, tz=NSK)
    assert reminder_due_at(msk(2026, 11, 11, 21, 30, tz=NSK), NSK) is None


def _plan(now, last, *, mode, at, tz="Europe/Moscow", start=None, access=lambda t: True):
    return plan_next(now=now, last_report_date=last, program_start_date=start, mode=mode,
                     checklist_time=at, tz=tz, access_at=access)


def test_plan_next_mode_switch_evening_to_morning():
    # в среду вечером отмечена среда; переключились на утро 8:30
    wed = date(2026, 11, 11)
    thu_morning = _plan(msk(2026, 11, 12, 8, 30), wed, mode=MORNING, at=time(8, 30))
    assert thu_morning.action == "wait" and thu_morning.report_date == date(2026, 11, 12)
    assert thu_morning.slot == msk(2026, 11, 13, 8, 30)  # в чт утром ничего
    fri_morning = _plan(msk(2026, 11, 13, 8, 30), wed, mode=MORNING, at=time(8, 30))
    assert fri_morning.action == "issue" and fri_morning.report_date == date(2026, 11, 12)  # в пт — за чт


def test_plan_next_mode_switch_morning_to_evening():
    # в среду утром отмечен вторник; переключились на вечер 20:00
    tue = date(2026, 11, 10)
    wed_evening = _plan(msk(2026, 11, 11, 20, 0), tue, mode=EVENING, at=time(20, 0))
    assert wed_evening.action == "issue" and wed_evening.report_date == date(2026, 11, 11)
    wed_noon = _plan(msk(2026, 11, 11, 12, 0), tue, mode=EVENING, at=time(20, 0))
    assert wed_noon.action == "wait" and wed_noon.slot == msk(2026, 11, 11, 20, 0)


def test_plan_next_time_change_after_delivery():
    # 9:00 → 8:00, уже 10:00 после доставки за вторник: сегодня второго нет, завтра в 8:00 — за среду
    tue = date(2026, 11, 10)
    plan = _plan(msk(2026, 11, 11, 10, 0), tue, mode=MORNING, at=time(8, 0))
    assert plan.action == "wait" and plan.report_date == date(2026, 11, 11) and plan.slot == msk(2026, 11, 12, 8, 0)


def test_plan_next_skips_missed_dates_and_days_without_access():
    start = date(2026, 11, 1)
    plan = _plan(msk(2026, 11, 20, 9, 0), None, mode=MORNING, at=time(8, 30), start=start)
    # длинная пауза: не перебираем месяц; даты 18-го и раньше закрыты, за 19-е — поздняя выдача сразу
    assert plan.action == "issue" and plan.report_date == date(2026, 11, 19)

    # доступ появился после слота: дата исключается
    access_from = msk(2026, 11, 20, 10, 0)
    plan = _plan(msk(2026, 11, 20, 10, 0), date(2026, 11, 17), mode=MORNING, at=time(8, 30),
                 access=lambda t: t >= access_from)
    assert plan.action == "wait" and plan.report_date == date(2026, 11, 20)
    # поздняя выдача: доступ есть и в слот, и сейчас, дедлайн не наступил
    plan = _plan(msk(2026, 11, 20, 15, 0), date(2026, 11, 18), mode=MORNING, at=time(8, 30))
    assert plan.action == "issue" and plan.report_date == date(2026, 11, 19)


def test_plan_next_without_history_is_none():
    assert _plan(msk(2026, 11, 20, 9, 0), None, mode=MORNING, at=time(8, 30)) is None


def test_deadline_boundaries_are_half_open():
    r = date(2026, 11, 11)
    d_eve = deadline_for(r, EVENING, "Europe/Moscow")
    assert d_eve - timedelta(seconds=1) < d_eve
    assert (msk(2026, 11, 12, 11, 59, 59) < d_eve) and not (msk(2026, 11, 12, 12, 0, 0) < d_eve)
    d_morn = deadline_for(r, MORNING, "Europe/Moscow")
    assert msk(2026, 11, 12, 23, 59, 59) < d_morn and not (msk(2026, 11, 13, 0, 0, 0) < d_morn)
