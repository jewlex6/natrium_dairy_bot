"""Сброс ученика с сохранением идентификатора, состояния демо и технической квоты."""

from datetime import datetime

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import TelegramUser, UserProfile
from natrium.services.users import get_profile, lock_telegram_user, user_data_tables

KEEP_TABLES = frozenset({"telegram_users", "demo_states", "diary_analysis_usage"})


def student_tables():
    """Таблицы с user_id в порядке удаления (сначала дочерние). Таблицы без user_id (checklist_lines)
    уходят каскадом ON DELETE CASCADE от checklists/assignments."""
    return user_data_tables(KEEP_TABLES)


async def reset_student(session: AsyncSession, user_id: int, now: datetime, *, default_timezone: str) -> dict[str, int]:
    """Удаляет данные ученика из всех таблиц с user_id и пересоздаёт пустой профиль («до /start»).

    Строки telegram_users, demo_states и diary_analysis_usage сохраняются. Ничего не коммитит.
    Возвращает {таблица: сколько строк удалено} (только непустые).
    """
    await lock_telegram_user(session, user_id)
    profile = await get_profile(session, user_id, lock=True)
    previous_revocation = profile.diary_sessions_revoked_at if profile is not None else None
    revoked_at = max(now, previous_revocation) if previous_revocation is not None else now
    removed: dict[str, int] = {}
    for table in student_tables():
        result = await session.execute(delete(table).where(table.c.user_id == user_id))
        if result.rowcount:
            removed[table.name] = result.rowcount
    await session.execute(insert(UserProfile).values(
        user_id=user_id, timezone=default_timezone, diary_sessions_revoked_at=revoked_at,
    ))
    for obj in list(session.identity_map.values()):  # загруженные до удаления объекты больше не соответствуют базе
        if not isinstance(obj, TelegramUser):
            session.expunge(obj)
    return removed
