"""Проверка часового пояса, сообщённого Telegram Mini App."""

from datetime import datetime, timedelta
from functools import cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

SETTINGS_PICKER = "settings:timezone_picker"
SYSTEM_ZONES = frozenset({"localtime", "posixrules", "Factory", "Etc/Unknown"})
SYSTEM_TREES = ("posix/", "right/")


@cache
def iana_zones() -> frozenset[str]:
    """Имена из tzdata без локальных файлов и альтернативных системных деревьев."""
    return frozenset(
        name for name in available_timezones()
        if name not in SYSTEM_ZONES and not name.startswith(SYSTEM_TREES)
    )


def check_device_zone(timezone: str, js_offset: int, now: datetime) -> None:
    """getTimezoneOffset возвращает минуты от местного времени до UTC."""
    if timezone not in iana_zones():
        raise ValueError("Неизвестный часовой пояс")
    try:
        zone = ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Неизвестный часовой пояс") from exc
    if now.astimezone(zone).utcoffset() != timedelta(minutes=-js_offset):
        raise ValueError("Смещение устройства не соответствует часовому поясу")
