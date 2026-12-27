"""Тренеры: назначение ученику, подтверждение администратором, контакт ученика и постановка уведомлений.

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


async def candidates(session: AsyncSession, trainer: Trainer) -> list[TelegramUser]:
    """Кто писал боту с этим username, пока тренер не подтверждён; последний писавший первым."""
    if trainer.telegram_id is not None:
        return []
    return list(await session.scalars(
        select(TelegramUser).where(func.lower(TelegramUser.username) == trainer.username)
        .order_by(TelegramUser.last_seen_at.desc(), TelegramUser.id.desc())
    ))


async def waiting_confirmation(session: AsyncSession) -> list[tuple[TelegramUser, TelegramUser]]:
    """(кандидат в тренеры, один из учеников этого тренера) по всем неподтверждённым тренерам с учениками."""
    students = (
        select(TelegramUser.trainer_id, func.min(TelegramUser.id).label("student_id"))
        .where(TelegramUser.trainer_id.is_not(None)).group_by(TelegramUser.trainer_id).subquery()
    )
    rows = (await session.execute(
        select(TelegramUser, students.c.student_id)
        .join(Trainer, func.lower(TelegramUser.username) == Trainer.username)
        .join(students, students.c.trainer_id == Trainer.id)
        .where(Trainer.telegram_id.is_(None))
        .order_by(TelegramUser.last_seen_at.desc(), TelegramUser.id.desc())
    )).all()
    return [(person, await session.get(TelegramUser, student_id)) for person, student_id in rows]


async def confirm_trainer(
    session: AsyncSession, user_id: int, telegram_id: int, *, actor_id: int, now: datetime,
) -> Trainer:
    """Подтверждает, что тренер ученика — этот человек. Коммит — на вызывающем."""
    # Сначала человек, потом тренер: тот же порядок, что у апдейта в боте. Имя до коммита не сменится.
    person = await session.scalar(
        select(TelegramUser).where(TelegramUser.telegram_id == telegram_id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    trainer = await session.scalar(
        select(Trainer).join(TelegramUser, TelegramUser.trainer_id == Trainer.id).where(TelegramUser.id == user_id)
        .with_for_update(of=Trainer).execution_options(populate_existing=True)
    )
    if trainer is None:
        raise TrainerError("Тренер у ученика изменился. Обнови страницу.")
    if trainer.telegram_id == telegram_id:
        return trainer  # повторное нажатие
    if trainer.telegram_id is not None:
        raise TrainerError("Тренер уже подтверждён другим человеком. Обнови страницу.")
    if person is None or (person.username or "").lower() != trainer.username:
        raise TrainerError("У этого человека уже другое имя в Telegram. Обнови страницу.")
    known = await session.scalar(
        select(Trainer).where(Trainer.telegram_id == telegram_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if known is None:
        trainer.telegram_id, trainer.linked_at, trainer.blocked_at = telegram_id, now, None
    else:  # уже тренер под прежним именем: записи сливаются в подтверждённую
        username = trainer.username
        await session.execute(
            update(TelegramUser).where(TelegramUser.trainer_id == trainer.id).values(trainer_id=known.id)
        )
        await session.execute(
            update(TrainerNotification).where(TrainerNotification.trainer_id == trainer.id)
            .values(trainer_id=known.id)
        )
        await session.execute(delete(Trainer).where(Trainer.id == trainer.id))
        known.username, known.blocked_at = username, None
        trainer = known
    record_change(
        session, actor_id=actor_id, action="trainer.confirm", object_key=trainer.id, now=now, user_id=user_id,
    )
    await session.flush()
    return trainer


async def assign_trainer(
    session: AsyncSession, user_id: int, username: str, *, actor_id: int, now: datetime,
) -> Trainer:
    """Назначает тренера; снимает только `unassign_trainer`. Коммит — на вызывающем."""
    if not (username or "").strip():
        raise TrainerError("Впиши @username тренера. Чтобы убрать тренера, нажми «Снять тренера»")
    return await _set_trainer(session, user_id, username, actor_id=actor_id, now=now)


async def unassign_trainer(session: AsyncSession, user_id: int, *, actor_id: int, now: datetime) -> None:
    """Снимает тренера вместе с неотправленными уведомлениями. Коммит — на вызывающем."""
    await _set_trainer(session, user_id, None, actor_id=actor_id, now=now)


async def _set_trainer(
    session: AsyncSession, user_id: int, username: str | None, *, actor_id: int, now: datetime,
) -> Trainer | None:
    student = await session.scalar(
        select(TelegramUser).where(TelegramUser.id == user_id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if student is None:
        raise TrainerError("Ученик не найден.")
    previous = student.trainer_id
    trainer = None
    if username is not None:
        trainer = await _find_or_create(session, normalize_username(username))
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


async def resolve_trainer(
    session: AsyncSession, telegram_id: int, username: str | None, *, now: datetime,
) -> Trainer | None:
    """Является ли отправитель личного апдейта тренером. Любой апдейт тренера снимает blocked_at.

    Тренера определяет только telegram_id, подтверждённый администратором (`confirm_trainer`).
    """
    name = (username or "").lower()
    trainer = await session.scalar(
        select(Trainer).where(Trainer.telegram_id == telegram_id).execution_options(populate_existing=True)
    )
    if trainer is None:
        return None
    if trainer.blocked_at is not None:
        trainer.blocked_at = None
    if name and name != trainer.username and USERNAME_RE.fullmatch(name):
        try:
            async with session.begin_nested():  # username занят другой записью: остаётся прежний
                await session.execute(update(Trainer).where(Trainer.id == trainer.id).values(username=name))
        except IntegrityError:
            pass
        await session.refresh(trainer)
    await session.flush()
    return trainer


async def student_contact(session: AsyncSession, user_id: int, settings: Settings) -> tuple[str, bool]:
    """(кому писать ученику, это его тренер). Без подтверждённого тренера — контакт администратора."""
    username = await session.scalar(
        select(Trainer.username).join(TelegramUser, TelegramUser.trainer_id == Trainer.id)
        .where(TelegramUser.id == user_id, Trainer.telegram_id.is_not(None))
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
