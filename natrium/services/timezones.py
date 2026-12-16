"""Список российских часовых поясов для кнопок и подпись «Москва (UTC+3)»."""

from datetime import datetime

from natrium.services.schedule import zone

TIMEZONES: tuple[tuple[str, str], ...] = (
    ("Калининград", "Europe/Kaliningrad"),
    ("Москва", "Europe/Moscow"),
    ("Самара", "Europe/Samara"),
    ("Екатеринбург", "Asia/Yekaterinburg"),
    ("Омск", "Asia/Omsk"),
    ("Новосибирск", "Asia/Novosibirsk"),
    ("Красноярск", "Asia/Krasnoyarsk"),
    ("Иркутск", "Asia/Irkutsk"),
    ("Якутск", "Asia/Yakutsk"),
    ("Владивосток", "Asia/Vladivostok"),
    ("Магадан", "Asia/Magadan"),
    ("Камчатка", "Asia/Kamchatka"),
)
_CITY = {iana: city for city, iana in TIMEZONES}


def utc_offset(tz: str, now: datetime) -> str:
    delta = now.astimezone(zone(tz)).utcoffset()
    minutes = int(delta.total_seconds() // 60) if delta else 0
    sign = "+" if minutes >= 0 else "-"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours}" + (f":{rest:02d}" if rest else "")


def tz_label(tz: str, now: datetime) -> str:
    """«Москва (UTC+3)»; для имён вне списка — «Asia/Tomsk (UTC+7)»."""
    return f"{_CITY.get(tz, tz)} ({utc_offset(tz, now)})"
