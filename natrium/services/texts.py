"""Тексты бота из таблицы bot_texts с подстановкой экранированных значений."""

import html
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import BotText
from natrium.seed.texts_data import BOT_TEXTS

_FALLBACK = {t["key"]: t["body"] for t in BOT_TEXTS}

MONTHS_GENITIVE = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
WEEKDAYS_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


async def load_texts(session: AsyncSession, keys: list[str]) -> dict[str, str]:
    rows = (await session.execute(select(BotText.key, BotText.body).where(BotText.key.in_(keys)))).all()
    found = {r.key: r.body for r in rows}
    return {k: found.get(k, _FALLBACK.get(k, "")) for k in keys}


def render(template: str, *, raw: dict[str, str] | None = None, **values: object) -> str:
    """Подставляет values с HTML-экранированием, raw — уже готовые HTML-фрагменты."""
    data = {k: html.escape(str(v)) for k, v in values.items()}
    data.update(raw or {})
    try:
        return template.format_map(_SafeDict(data))
    except (ValueError, IndexError, AttributeError):
        # Текст из админки с одиночной фигурной скобкой не должен ронять бота.
        return template


async def text(session: AsyncSession, key: str, *, raw: dict[str, str] | None = None, **values: object) -> str:
    return render((await load_texts(session, [key]))[key], raw=raw, **values)


def format_date(moment: datetime, tz: str) -> str:
    """«4 января 2027» в часовом поясе пользователя."""
    local = moment.astimezone(ZoneInfo(tz))
    return f"{local.day} {MONTHS_GENITIVE[local.month - 1]} {local.year}"


def format_moment(moment: datetime, tz: str) -> str:
    """Дата и время в поясе ученика, обычным текстом."""
    local = moment.astimezone(ZoneInfo(tz))
    return f"{local:%d.%m.%Y %H:%M:%S} ({tz}, UTC{local:%z})"


def format_report_date(day: date) -> str:
    """«ср, 11 ноября» — дата отчётного дня."""
    return f"{WEEKDAYS_SHORT[day.weekday()]}, {day.day} {MONTHS_GENITIVE[day.month - 1]}"
