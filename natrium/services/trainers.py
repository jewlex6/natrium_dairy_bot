"""Тренеры: назначение ученику, опознание по диалогу, контакт ученика и постановка уведомлений.

Сервис не вызывает Telegram и не коммитит.
"""

from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings, get_settings
from natrium.models import TelegramUser, Trainer, TrainerNotification
from natrium.services.access import format_access_day, get_access_status
from natrium.services.admin_contact import PREFIX_RE, USERNAME_RE, contact_text
from natrium.services.admins import record_change
from natrium.services.progression_rules import counted_days
from natrium.services.texts import load_texts, render

class TrainerError(ValueError):
    """Текст понятен администратору."""


def normalize_username(value: str) -> str:
    name = PREFIX_RE.sub("", (value or "").strip(), count=1).rstrip("/")
    if not USERNAME_RE.fullmatch(name):
        raise TrainerError(
            "Некорректный username тренера: нужны 4–32 символа (латиница, цифры, _), первый символ — буква. "
            "Можно указать @name или ссылку t.me/name."
        )
    return name.lower()


async def _find_or_create(session: AsyncSession, username: str) -> Trainer:
    await session.execute(
        insert(Trainer).values(username=username).on_conflict_do_nothing(index_elements=[Trainer.username])
    )
    trainer = await session.scalar(
        select(Trainer).where(Trainer.username == username).with_for_update()
        .execution_options(populate_existing=True)
    )
    assert trainer is not None
    return trainer


async def _link_known_dialog(session: AsyncSession, trainer: Trainer, now: datetime) -> None:
    """Username уже принадлежит ровно одному пользователю бота: диалог есть, ждать сообщения не нужно."""
    if trainer.telegram_id is not None:
        return
    found = list((await session.scalars(
        select(TelegramUser.telegram_id).where(func.lower(TelegramUser.username) == trainer.username).limit(2)
    )).all())
    if len(found) != 1:
        return
    if await session.scalar(select(Trainer.id).where(Trainer.telegram_id == found[0])) is not None:
        return
    trainer.telegram_id, trainer.linked_at = found[0], now


async def assign_trainer(
    session: AsyncSession, user_id: int, username: str, *, actor_id: int, now: datetime,
) -> Trainer | None:
    """Назначает тренера (пустая строка — снимает). Коммит — на вызывающем."""
    student = await session.scalar(
        select(TelegramUser).where(TelegramUser.id == user_id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if student is None:
        raise TrainerError("Ученик не найден.")
    previous = student.trainer_id
    trainer = None
    if (username or "").strip():
        trainer = await _find_or_create(session, normalize_username(username))
        await _link_known_dialog(session, trainer, now)
    new_id = trainer.id if trainer else None
    if new_id == previous:
        return trainer
    student.trainer_id = new_id
    pending = (TrainerNotification.user_id == user_id, TrainerNotification.state == "pending")
    if trainer is None:
        await session.execute(delete(TrainerNotification).where(*pending))
    else:
        await session.execute(update(TrainerNotification).where(*pending).values(trainer_id=trainer.id))
    record_change(
        session, actor_id=actor_id, action="trainer.assign" if trainer else "trainer.unassign",
        object_key=trainer.id if trainer else previous, now=now, user_id=user_id,
    )
    await session.flush()
    return trainer


async def _absorb_unlinked(session: AsyncSession, trainer: Trainer, username: str) -> None:
    """Админ успел вписать новый username тренера раньше, чем тот написал боту: сливаем вторую запись с основной."""
    twin = await session.scalar(
        select(Trainer.id).where(Trainer.username == username, Trainer.telegram_id.is_(None), Trainer.id != trainer.id)
        .with_for_update()
    )
    if twin is None:
        return
    await session.execute(update(TelegramUser).where(TelegramUser.trainer_id == twin).values(trainer_id=trainer.id))
    await session.execute(
        update(TrainerNotification).where(TrainerNotification.trainer_id == twin).values(trainer_id=trainer.id)
    )
    await session.execute(delete(Trainer).where(Trainer.id == twin))


async def resolve_trainer(
    session: AsyncSession, telegram_id: int, username: str | None, *, now: datetime,
) -> Trainer | None:
    """Является ли отправитель личного апдейта тренером. Любой апдейт тренера снимает blocked_at."""
    name = (username or "").lower()
    trainer = await session.scalar(
        select(Trainer).where(Trainer.telegram_id == telegram_id).execution_options(populate_existing=True)
    )
    if trainer is None:
        if not name:
            return None
        claimed = await session.scalar(
            update(Trainer).where(Trainer.username == name, Trainer.telegram_id.is_(None))
            .values(telegram_id=telegram_id, linked_at=now, blocked_at=None).returning(Trainer.id)
        )
        if claimed is None:
            return None
        return await session.get(Trainer, claimed, populate_existing=True)
    if trainer.blocked_at is not None:
        trainer.blocked_at = None
    if name and name != trainer.username and USERNAME_RE.fullmatch(name):
        await _absorb_unlinked(session, trainer, name)
        try:
            async with session.begin_nested():  # username занят другим тренером: остаётся прежний
                await session.execute(update(Trainer).where(Trainer.id == trainer.id).values(username=name))
        except IntegrityError:
            pass
        await session.refresh(trainer)
    await session.flush()
    return trainer


async def student_contact(session: AsyncSession, user_id: int, settings: Settings) -> tuple[str, bool]:
    """(кому писать ученику, это его тренер). Без тренера — контакт администратора."""
    username = await session.scalar(
        select(Trainer.username).join(TelegramUser, TelegramUser.trainer_id == Trainer.id)
        .where(TelegramUser.id == user_id)
    )
    if username:
        return f"@{username}", True
    return await contact_text(session, settings), False


async def enqueue_notification(
    session: AsyncSession, *, trainer_id: int, user_id: int, kind: str, ref_key: str, body: str,
    not_before: datetime,
) -> None:
    await session.execute(
        insert(TrainerNotification)
        .values(trainer_id=trainer_id, user_id=user_id, kind=kind, ref_key=ref_key, body=body, not_before=not_before)
        .on_conflict_do_nothing(index_elements=[TrainerNotification.ref_key])
    )


async def notify_stage_completed(
    session: AsyncSession, user_id: int, stage_data: dict, *, now: datetime, not_before: datetime,
) -> None:
    """Ставит тренеру ученика уведомление о пройденном этапе. Без тренера ничего не делает."""
    student = await session.scalar(
        select(TelegramUser).where(TelegramUser.id == user_id).execution_options(populate_existing=True)
    )
    if student is None or student.trainer_id is None:
        return
    status = await get_access_status(session, user_id, now=now)
    access_key = "trainer.access_until" if status.is_active and status.ends_at else f"trainer.access_{status.text_state}"
    texts = await load_texts(session, ["trainer.stage_completed", access_key])
    ends_on = format_access_day(status.ends_at, get_settings().default_timezone) if status.ends_at else ""
    stage = stage_data["stage"]
    body = render(
        texts["trainer.stage_completed"], student=student.display_name,
        username=f" (@{student.username})" if student.username else "", stage=stage,
        stage_name=stage_data["name"], done=stage_data["completed_days"], total=counted_days(stage_data),
        raw={"access": render(texts[access_key], ends_on=ends_on)},
    )
    await enqueue_notification(
        session, trainer_id=student.trainer_id, user_id=user_id, kind="stage_completed",
        ref_key=f"stage:{user_id}:{stage}", body=body, not_before=not_before,
    )
