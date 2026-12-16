"""Регистрация ученика по Telegram ID."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Table, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.db import Base
from natrium.models import TelegramUser, UserProfile


def user_data_tables(keep_tables: frozenset[str]) -> list[Table]:
    """Таблицы данных ученика в порядке удаления. Строки чек-листа уходят каскадом."""
    return [
        table for table in reversed(Base.metadata.sorted_tables)
        if "user_id" in table.c and table.name not in keep_tables
    ]


@dataclass(frozen=True)
class TelegramIdentity:
    telegram_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    language_code: str | None = None


async def register_user(
    session: AsyncSession, who: TelegramIdentity, *, now: datetime, default_timezone: str
) -> tuple[TelegramUser, bool]:
    """Атомарно создаёт или обновляет пользователя. Возвращает (пользователь, создан_ли).

    INSERT ... ON CONFLICT (telegram_id) гарантирует одну запись даже при гонке апдейтов.
    Профиль создаётся вместе с пользователем, повторно не трогается.
    """
    values = {
        "telegram_id": who.telegram_id,
        "username": who.username,
        "first_name": who.first_name,
        "last_name": who.last_name,
        "language_code": who.language_code,
        "created_at": now,
        "last_seen_at": now,
    }
    stmt = insert(TelegramUser).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[TelegramUser.telegram_id],
        set_={
            "username": stmt.excluded.username,
            "first_name": stmt.excluded.first_name,
            "last_name": stmt.excluded.last_name,
            "language_code": stmt.excluded.language_code,
            "last_seen_at": stmt.excluded.last_seen_at,
        },
    ).returning(TelegramUser.id, literal_column("(xmax = 0)").label("inserted"))
    row = (await session.execute(stmt)).one()
    created = bool(row.inserted)  # xmax = 0 только у только что вставленной строки

    await session.execute(
        insert(UserProfile)
        .values(user_id=row.id, timezone=default_timezone)
        .on_conflict_do_nothing(index_elements=[UserProfile.user_id])
    )
    user = await session.get(TelegramUser, row.id, populate_existing=True)
    assert user is not None
    return user, created


async def get_profile(session: AsyncSession, user_id: int, *, lock: bool = False) -> UserProfile | None:
    stmt = select(UserProfile).where(UserProfile.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def lock_telegram_user(session: AsyncSession, user_id: int) -> TelegramUser | None:
    """Блокирует изменения пользователя, сохраняя возможность ссылаться на его ID по FK."""
    return await session.get(TelegramUser, user_id, with_for_update={"key_share": True}, populate_existing=True)
