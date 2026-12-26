"""Доступ ученика: есть или нет. Периоды, их состояние и даты.

Даты доступа считаются и показываются в settings.default_timezone — одна дата для админки и бота.
Действия администратора с журналом и сообщениями — в services/students.py.
Блокировка строки пользователя упорядочивает все изменения его периодов.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import AccessPeriod, TelegramUser
from natrium.services.texts import format_date

# none — учеником не был; expired — вышла дата; removed — убрали вручную
AccessState = Literal["none", "active", "expired", "removed"]


class AccessError(ValueError):
    """Текст понятен администратору."""


@dataclass(frozen=True)
class AccessStatus:
    state: AccessState
    ends_at: datetime | None = None  # active: None — бессрочно; expired/removed: когда закончился
    since: datetime | None = None  # начало последнего периода

    @property
    def is_active(self) -> bool:
        return self.state == "active"

    @property
    def text_state(self) -> str:
        """Ключ текстов бота: снятый вручную видит то же, что и при окончании по дате."""
        return "expired" if self.state == "removed" else self.state


def access_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise AccessError("Для доступа требуется время с часовым поясом")
    return moment.astimezone(UTC)


def access_is_active(now: datetime):
    """Условие по AccessPeriod: доступ открыт в момент now."""
    now = access_utc(now)
    return and_(AccessPeriod.starts_at <= now, or_(AccessPeriod.ends_at.is_(None), AccessPeriod.ends_at > now))


def access_states(now: datetime):
    """Подзапрос: по строке на пользователя с начавшимися периодами — user_id, state, starts_at, ends_at."""
    now = access_utc(now)
    active = access_is_active(now)
    state = case((active, "active"), (AccessPeriod.removed_at.is_not(None), "removed"), else_="expired")
    return (
        select(AccessPeriod.user_id, state.label("state"), AccessPeriod.starts_at, AccessPeriod.ends_at)
        .where(AccessPeriod.starts_at <= now)
        .ext(distinct_on(AccessPeriod.user_id))
        .order_by(AccessPeriod.user_id, active.desc(), AccessPeriod.starts_at.desc(), AccessPeriod.id.desc())
        .subquery()
    )


def access_end(last_day: date, tz: str) -> datetime:
    """Последний день включительно: начало следующих суток в tz, в UTC."""
    return datetime.combine(last_day + timedelta(days=1), time(), tzinfo=ZoneInfo(tz)).astimezone(UTC)


def access_last_day(ends_at: datetime, tz: str) -> date:
    return (access_utc(ends_at) - timedelta(microseconds=1)).astimezone(ZoneInfo(tz)).date()


def format_access_day(ends_at: datetime, tz: str) -> str:
    """«25 января 2027» — последний день доступа."""
    return format_date(datetime.combine(access_last_day(ends_at, tz), time(12), tzinfo=ZoneInfo(tz)), tz)


async def get_access_status(session: AsyncSession, user_id: int, *, now: datetime) -> AccessStatus:
    return (await get_access_statuses(session, [user_id], now=now))[user_id]


async def get_access_statuses(session: AsyncSession, user_ids: list[int], *, now: datetime) -> dict[int, AccessStatus]:
    if not user_ids:
        return {}
    states = access_states(now)
    rows = (await session.execute(select(states).where(states.c.user_id.in_(user_ids)))).all()
    found = {r.user_id: AccessStatus(r.state, r.ends_at, r.starts_at) for r in rows}
    return {uid: found.get(uid, AccessStatus("none")) for uid in user_ids}


async def access_history(session: AsyncSession, user_id: int) -> list[AccessPeriod]:
    stmt = (
        select(AccessPeriod).where(AccessPeriod.user_id == user_id)
        .order_by(AccessPeriod.starts_at.desc(), AccessPeriod.id.desc())
    )
    return list((await session.scalars(stmt)).all())


async def lock_user(session: AsyncSession, user_id: int) -> None:
    """Все изменения доступа идут под блокировкой строки пользователя."""
    locked = await session.scalar(select(TelegramUser.id).where(TelegramUser.id == user_id).with_for_update())
    if locked is None:
        raise AccessError("Пользователь не найден")


async def active_period(session: AsyncSession, user_id: int, now: datetime) -> AccessPeriod | None:
    return await session.scalar(
        select(AccessPeriod).where(AccessPeriod.user_id == user_id, access_is_active(now))
        .order_by(AccessPeriod.starts_at.desc()).limit(1).execution_options(populate_existing=True)
    )


async def open_period(
    session: AsyncSession, user_id: int, *, starts_at: datetime, ends_at: datetime | None = None,
    admin_id: int | None = None,
) -> AccessPeriod:
    """Новый период без журнала и сообщений (действия админки и демо-сценарии). Коммит — на вызывающем."""
    await lock_user(session, user_id)
    starts_at = access_utc(starts_at)
    period = AccessPeriod(
        user_id=user_id, starts_at=starts_at, ends_at=None if ends_at is None else access_utc(ends_at),
        granted_by_admin_id=admin_id, created_at=starts_at,
    )
    session.add(period)
    await session.flush()
    return period
