"""Очки демо-ученика, заданные вручную в админке."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import PointsLedger, TelegramUser
from natrium.services.demo.guard import DemoError, ensure_demo
from natrium.services.progression import lock_profile
from natrium.services.rewards import get_rewards
from natrium.services.rewards_rules import status_for_points

MAX_POINTS = 1_000_000


def parse_points(raw: str) -> int:
    value = "".join(raw.split())
    if not (value.isascii() and value.isdigit()) or len(value) > 9 or int(value) > MAX_POINTS:
        raise DemoError(f"Очки — целое число от 0 до {MAX_POINTS}.")
    return int(value)


async def set_points(
    session: AsyncSession, user: TelegramUser, points: int, now: datetime, settings: Settings,
) -> None:
    """Задаёт доступные очки. Разница пишется в журнал, чтобы пересборка наград дала ту же сумму.

    Траты на заморозки сохраняются, статус пересчитывается по заработанной сумме и может понизиться.
    Сообщение о статусе не отправляется. Не коммитит.
    """
    ensure_demo(settings, user)
    await lock_profile(session, user.id)
    r = await get_rewards(session, user.id)
    if points == r.points:
        return
    session.add(PointsLedger(
        user_id=user.id, event_key=f"demo:points:{uuid4()}", reason="demo_adjust", points=points - r.points,
        created_at=now,
    ))
    r.points = points
    r.status_key = status_for_points(r.earned_points)
    await session.flush()
