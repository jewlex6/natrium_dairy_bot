"""«Открыть пищевой дневник»: демо-ученик сразу переходит на уровень дневника без сброса данных."""

from datetime import datetime

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import Assignment, Checklist, Level, ProgramWeek, TelegramUser
from natrium.services import assignments as asg
from natrium.services import food_journal, progression
from natrium.services.access import get_access_status
from natrium.services.demo.guard import DemoError, ensure_demo
from natrium.services.level_variants import MAIN_VARIANT
from natrium.services.rewards import get_rewards
from natrium.services.users import lock_telegram_user


async def open_food_diary(session: AsyncSession, user: TelegramUser, now: datetime, settings: Settings) -> str:
    """Не коммитит. Возвращает текст уведомления."""
    ensure_demo(settings, user)
    await lock_telegram_user(session, user.id)
    profile = await progression.lock_profile(session, user.id)
    if profile is None or profile.onboarding_completed_at is None:
        raise DemoError("Настройка программы не завершена: пройдите онбординг в приложении или подготовьте сценарий.")
    if not (await get_access_status(session, user.id, now=now)).is_active:
        raise DemoError("Нет активного доступа: выдайте его в карточке ученика и повторите.")
    await get_rewards(session, user.id)  # порядок блокировок: профиль → награды → назначения
    if (await food_journal.get_access(session, user.id, now)).is_open:
        await food_journal.announce_open(session, user.id, now, immediate=True, repeat=True)
        return "Дневник уже открыт: данные не менялись, объявление отправлено ещё раз."
    await asg.lock_catalog_direction(session, "nutrition")
    level = await session.scalar(
        select(Level).where(Level.key == food_journal.LEVEL_KEY).execution_options(populate_existing=True))
    if level is None or not level.is_active:
        raise DemoError("Уровень «Пищевой дневник» отключён: включите его в «Каталоге» и повторите.")
    week, live = await _current_week(session, user.id, now)

    nutrition = list((await session.scalars(
        select(Assignment).where(Assignment.user_id == user.id, Assignment.direction_code == "nutrition",
                                 Assignment.status.in_(("setup", "scheduled", "deferred", "active")))
        .with_for_update().execution_options(populate_existing=True)
    )).all())
    for a in nutrition:
        if a.status in ("setup", "scheduled"):
            await session.delete(a)
        elif a.status == "deferred":
            await progression._close(session, a, reason="replaced", week=week, now=now)
        elif a.return_of_assignment_id is not None:  # возвращённая привычка не должна закрепиться второй раз
            await progression._close(session, a, reason="reconsolidated", week=week, now=now)
    await session.flush()

    a = await asg.create_next_assignment(session, user.id, level)
    await _configure(session, a, now)
    a.status, a.starts_program_week = "scheduled", week
    await session.flush()
    redraw: list[int] = []
    if live:
        redraw = await progression._transition(
            session, user.id, week, now, live=True, extra_directions=["nutrition"])
    else:
        await progression.prepare_week(session, user.id, week, now)
    await food_journal.announce_open(
        session, user.id, now, immediate=True, repeat=True, redraw_checklist_ids=redraw)
    return "Ученик переведён на уровень «Пищевой дневник»: задание уже действует."


async def _current_week(session: AsyncSession, user_id: int, now: datetime) -> tuple[int, bool]:
    """(программная неделя, с которой действует задание; есть ли в ней уже выданные чек-листы)."""
    latest = await progression.latest_week(session, user_id)
    if latest == 0:
        return 1, False
    closed = await session.scalar(select(exists().where(
        ProgramWeek.user_id == user_id, ProgramWeek.program_week == latest)))
    if closed:
        return latest + 1, False
    total, last_day, waiting = (await session.execute(
        select(func.count(), func.max(Checklist.week_day),
               func.count().filter(Checklist.closed_at.is_(None), Checklist.deadline_at > now))
        .where(Checklist.user_id == user_id, Checklist.program_week == latest)
    )).one()
    if total == 7 and last_day == 7 and not waiting:
        raise DemoError("Неделя закончилась, но её итог ещё не подведён: повторите через минуту.")
    return latest, True


async def _configure(session: AsyncSession, a: Assignment, now: datetime) -> None:
    """Настройки по умолчанию: полная частота, подготовительный шаг «потом»."""
    if a.setup_step == "variant":
        await asg.choose_variant(session, a, MAIN_VARIANT)
    while a.setup_step == "frequency":
        await asg.choose_frequency(session, a, asg.frequency_options(a)[-1])
    if a.setup_step == "days":
        count = asg.week_target(a) if a.level_snapshot["cadence"] == "weekly" else 7
        for day in sorted(set(range(count)).symmetric_difference(a.planned_weekdays or [])):
            await asg.toggle_day(session, a, day)
        await asg.confirm_days(session, a)
    if a.setup_step == "params":
        param = asg.missing_required_params(a)[0]
        raise DemoError(f"Уровень требует параметр «{param['key']}»: настройте задание вручную в приложении.")
    if a.setup_step == "prep":
        await asg.answer_prep_step(session, a, done=False, now=now)
