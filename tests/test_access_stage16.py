"""Даты доступа: последний день включительно, переходы на летнее и зимнее время."""

from datetime import UTC, date, datetime, timedelta

import pytest

from natrium.services.access import access_end, access_last_day, format_access_day


@pytest.mark.parametrize(
    ("day", "tz", "end"),
    [
        (date(2027, 1, 25), "Europe/Moscow", datetime(2027, 1, 25, 21, tzinfo=UTC)),
        (date(2026, 3, 8), "America/New_York", datetime(2026, 3, 9, 4, tzinfo=UTC)),
        (date(2026, 11, 1), "America/New_York", datetime(2026, 11, 2, 5, tzinfo=UTC)),
    ],
)
def test_last_day_is_inclusive(day, tz, end):
    assert access_end(day, tz) == end
    assert access_last_day(end, tz) == day
    assert access_last_day(end - timedelta(seconds=1), tz) == day
    assert access_last_day(end + timedelta(seconds=1), tz) == day + timedelta(days=1)


def test_day_is_shown_without_time():
    assert format_access_day(access_end(date(2027, 1, 25), "Europe/Moscow"), "Europe/Moscow") == "25 января 2027"
    # старый период, закончившийся посреди дня: последний день — этот же
    assert format_access_day(datetime(2027, 1, 25, 9, 30, tzinfo=UTC), "Europe/Moscow") == "25 января 2027"
