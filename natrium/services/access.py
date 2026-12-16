"""Сервис доступа: статус и выдача/продление/возобновление.

Правила demo-decisions.md:
  * администратор выдаёт доступ на 28 дней;
  * продление активного доступа добавляет дни к дате окончания (период начинается с конца текущего);
  * возобновление истёкшего начинается с текущего момента.

Блокировка строки ученика упорядочивает операции с его периодами. Уникальность request_key
и INSERT ON CONFLICT защищают также от одновременного использования ключа у разных учеников.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import AccessPeriod, TelegramUser

AccessState = Literal["none", "active", "expired"]
REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class AccessError(ValueError):
    pass


@dataclass(frozen=True)
class AccessStatus:
    state: AccessState
    ends_at: datetime | None  # для active — до какого момента открыт, для expired — когда закончился

    @property
    def is_active(self) -> bool:
        return self.state == "active"


@dataclass(frozen=True)
class GrantResult:
    period: AccessPeriod
    created: bool  # False — повтор запроса с тем же ключом
    status: AccessStatus


def access_utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise AccessError("Для доступа требуется время с часовым поясом")
    return moment.astimezone(UTC)


def format_access_end(moment: datetime, tz: str) -> str:
    """Дата и время в поясе ученика, обычным текстом."""
    local = access_utc(moment).astimezone(ZoneInfo(tz))
    return f"{local:%d.%m.%Y %H:%M:%S} ({tz}, UTC{local:%z})"


def _status(has_any: bool, active_now: bool, last_end: datetime | None) -> AccessStatus:
    if not has_any:
        return AccessStatus("none", None)
    return AccessStatus("active" if active_now else "expired", last_end)


def access_status_columns(now: datetime):
    """Общие агрегаты для единичной, групповой и списочной проверки доступа."""
    now = access_utc(now)
    return (
        func.count(AccessPeriod.id).label("n"),
        func.coalesce(
            func.bool_or(and_(AccessPeriod.starts_at <= now, AccessPeriod.ends_at > now)), False
        ).label("active_now"),
        func.max(AccessPeriod.ends_at).label("last_end"),
    )


async def get_access_status(session: AsyncSession, user_id: int, *, now: datetime) -> AccessStatus:
    row = (await session.execute(select(*access_status_columns(now)).where(AccessPeriod.user_id == user_id))).one()
    return _status(row.n > 0, bool(row.active_now), row.last_end)


async def get_access_statuses(session: AsyncSession, user_ids: list[int], *, now: datetime) -> dict[int, AccessStatus]:
    if not user_ids:
        return {}
    rows = (
        await session.execute(
            select(AccessPeriod.user_id, *access_status_columns(now))
            .where(AccessPeriod.user_id.in_(user_ids))
            .group_by(AccessPeriod.user_id)
        )
    ).all()
    found = {r.user_id: _status(True, bool(r.active_now), r.last_end) for r in rows}
    return {uid: found.get(uid, AccessStatus("none", None)) for uid in user_ids}


async def grant_access(
    session: AsyncSession,
    *,
    user_id: int,
    request_key: str,
    now: datetime,
    days: int = 28,
    admin_id: int | None = None,
) -> GrantResult:
    """Выдаёт, продлевает или возобновляет доступ. Коммит — на вызывающем."""
    if not REQUEST_KEY_RE.fullmatch(request_key or ""):
        raise AccessError("Некорректный ключ запроса")
    now = access_utc(now)

    locked = await session.scalar(
        select(TelegramUser.id).where(TelegramUser.id == user_id).with_for_update()
    )
    if locked is None:
        raise AccessError("Пользователь не найден")

    by_key = select(AccessPeriod).where(AccessPeriod.request_key == request_key)
    existing = await session.scalar(by_key)
    if existing is not None:
        return await _replay_grant(session, existing, user_id, now)
    if not 1 <= days <= 365:
        raise AccessError("Срок доступа должен быть от 1 до 365 дней")

    last_end = await session.scalar(select(func.max(AccessPeriod.ends_at)).where(AccessPeriod.user_id == user_id))
    if last_end is None:
        kind, starts_at = "grant", now
    elif last_end > now:
        # Запрос со старым now может получить блокировку после более поздней выдачи.
        kind, starts_at = "extend", access_utc(last_end)
    else:
        kind, starts_at = "renew", now

    stmt = insert(AccessPeriod).values(
        user_id=user_id,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(days=days),
        days=days,
        kind=kind,
        request_key=request_key,
        granted_by_admin_id=admin_id,
        created_at=now,
    ).on_conflict_do_nothing(index_elements=[AccessPeriod.request_key]).returning(AccessPeriod)
    period = await session.scalar(stmt)
    if period is None:
        # При READ COMMITTED новый запрос видит период победителя гонки.
        existing = await session.scalar(by_key)
        if existing is None:
            raise AccessError("Конфликт ключа запроса. Обновите форму доступа")
        return await _replay_grant(session, existing, user_id, now)
    return GrantResult(period, True, await get_access_status(session, user_id, now=now))


async def _replay_grant(
    session: AsyncSession, period: AccessPeriod, user_id: int, now: datetime
) -> GrantResult:
    if period.user_id != user_id:
        raise AccessError("Ключ запроса уже использован для другого пользователя")
    return GrantResult(period, False, await get_access_status(session, user_id, now=now))


async def access_history(session: AsyncSession, user_id: int) -> list[AccessPeriod]:
    stmt = select(AccessPeriod).where(AccessPeriod.user_id == user_id).order_by(AccessPeriod.created_at.desc())
    return list((await session.scalars(stmt)).all())

