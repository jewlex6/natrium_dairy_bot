"""Одноразовое подтверждение и сброс пользовательских данных."""

from datetime import datetime, timedelta
from hmac import compare_digest
from secrets import token_urlsafe

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import Clock
from natrium.models import TelegramUser, UserProfile
from natrium.models.users import DeletionEvent, DeletionLogState
from natrium.services.users import get_profile, lock_telegram_user, user_data_tables

CONFIRMATION_TTL = timedelta(minutes=5)
KEEP_TABLES = frozenset({"telegram_users", "access_periods", "diary_analysis_usage"})


async def request_deletion(session: AsyncSession, user_id: int, clock: Clock) -> str | None:
    if await lock_telegram_user(session, user_id) is None:
        return None
    profile = await get_profile(session, user_id, lock=True)
    if profile is None:
        return None
    token = token_urlsafe(24)
    profile.delete_data_token = token
    profile.delete_data_expires_at = clock.now() + CONFIRMATION_TTL
    return token


async def resolve_deletion(
    session: AsyncSession, user_id: int, token: str, clock: Clock, *,
    confirm: bool, default_timezone: str,
) -> bool:
    """Возвращает True при принятом подтверждении или отмене. Коммит выполняет вызывающий код."""
    # Строка пользователя переживает сброс. Порядок блокировок совпадает с ботом и API.
    user = await lock_telegram_user(session, user_id)
    if user is None:
        return False
    profile = await get_profile(session, user_id, lock=True)
    now = clock.now()
    if (
        profile is None or profile.delete_data_token is None or profile.delete_data_expires_at is None
        or profile.delete_data_expires_at <= now
        or not compare_digest(profile.delete_data_token.encode(), token.encode())
    ):
        return False

    if not confirm:
        profile.delete_data_token = None
        profile.delete_data_expires_at = None
        return True

    await reset_profile(session, user, profile, revoked_at=now, default_timezone=default_timezone)
    position = (await session.execute(
        update(DeletionLogState).where(DeletionLogState.id == 1)
        .values(position=DeletionLogState.position + 1).returning(DeletionLogState.position)
    )).scalar_one()
    session.add(DeletionEvent(
        position=position, owner_id=user.recovery_id, generation=user.profile_generation - 1, occurred_at=now,
    ))
    return True


async def reset_profile(
    session: AsyncSession, user: TelegramUser, profile: UserProfile | None, *,
    revoked_at: datetime, default_timezone: str,
) -> None:
    """Сбрасывает заблокированного владельца при подтверждении и при воспроизведении журнала."""
    user_id = user.id
    if profile is not None and profile.diary_sessions_revoked_at is not None:
        revoked_at = max(revoked_at, profile.diary_sessions_revoked_at)
    for table in user_data_tables(KEEP_TABLES):
        await session.execute(delete(table).where(table.c.user_id == user_id))
    if profile is not None:
        session.expunge(profile)
    session.add(UserProfile(user_id=user_id, timezone=default_timezone, diary_sessions_revoked_at=revoked_at))
    user.username = user.first_name = user.last_name = user.language_code = None
    user.profile_generation += 1
    await session.flush()
