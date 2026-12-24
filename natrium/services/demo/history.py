"""Проигрыватель истории одного демо-ученика: настоящие сервисы с виртуальными моментами в прошлом.

Это НЕ планировщик: `ChecklistScheduler.tick` глобальный и шлёт в Telegram. Проигрыватель сам зовёт те же сервисы
(`issue_checklist`, `mark_line`, `close_checklist`, `close_due_weeks_detailed`, `answer_offer`, …) с `now` = слот,
момент отметки или дедлайн. Благодаря этому очки, серия, недели, уровни и события — настоящие.

Календарь истории считается от реального «сейчас» (`self.now`): последний отчётный день R_last выбирается так, чтобы
`deadline_for(R_last) <= now`. Тогда ближайший реальный тик планировщика закроет R_last (если он оставлен
незакрытым), закроет неделю, поставит итоги в очередь и отправит их.

Ничего не коммитит и не зовёт Telegram: вся подготовка — в одной транзакции вызывающего.

Минимальный пример (так устроены сценарии)::

    p = HistoryPlayer(session, user.id, settings, now=now)
    first, last = p.calendar(days=14)
    await p.onboard(at, levels=DEMO_LEVELS, start_date=first)
    await p.grant_covering(at, through=slot_of_last_day)
    await p.play_week(first, {"activity": 6})
    await p.play_week(first + timedelta(days=7), {"activity": 7}, close_last=False)
    await p.finish()
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import (
    Assignment,
    BotOutbox,
    Checklist,
    ChecklistLine,
    HabitCheck,
    Level,
    ProgressOffer,
    TelegramUser,
    UserProfile,
)
from natrium.services import assignments as asg
from natrium.services.access import GrantResult, grant_access
from natrium.services.checklists import ALLOWED_ACTIONS, close_checklist, issue_checklist, mark_line
from natrium.services.content import queue_user_content
from natrium.services.demo.constants import (
    DEMO_ACCESS_DAYS,
    DEMO_CHECKLIST_TIME,
    DEMO_TIMEZONE,
    HISTORY_NOTE,
)
from natrium.services.demo.guard import DemoError
from natrium.services.events import record_event
from natrium.services.level_variants import MAIN_VARIANT
from natrium.services.nutrition.report_delivery import REPORT_KIND
from natrium.services.progression import answer_habit_check, answer_offer, close_due_weeks_detailed
from natrium.services.rewards import RebuildReport, rebuild_rewards
from natrium.services.schedule import MORNING, deadline_for, local_today, slot_for
from natrium.services.workouts import typed_workouts

# Уровни по умолчанию: по одному ежедневному уровню в трёх направлениях (цель недели — 6 из 7).
DEMO_LEVELS: dict[str, dict[str, Any]] = {
    "nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {},
}
MARK_STEP = timedelta(minutes=10)  # отметки строк идут с шагом от слота

Marks = dict[str, str] | Callable[[ChecklistLine], str | None] | None


@dataclass(frozen=True)
class HistoryCalendar:
    first: date  # первый отчётный день истории
    last: date  # последний: deadline_for(last) <= now


def last_closable_date(now: datetime, mode: str, tz: str) -> date:
    """Последняя отчётная дата, дедлайн которой уже наступил к `now`."""
    day = local_today(now, tz) - timedelta(days=4)
    while deadline_for(day + timedelta(days=1), mode, tz) <= now:
        day += timedelta(days=1)
    return day


class HistoryPlayer:
    """Проигрыватель истории: `onboard` → `grant*` → `play_day` / `play_week` → `finish`."""

    def __init__(self, session: AsyncSession, user_id: int, settings: Settings, *, now: datetime) -> None:
        self.session = session
        self.user_id = user_id
        self.settings = settings
        self.now = now  # реальное «сейчас» (момент вызова); история целиком лежит до него
        self.mode = MORNING
        self.checklist_time: time = DEMO_CHECKLIST_TIME
        self.tz = DEMO_TIMEZONE
        self.last_close_at: datetime | None = None  # момент последнего закрытия дня/недели (для ответов на карточки)
        self._grants = 0

    # --- календарь ---------------------------------------------------------------------------------------

    def calendar(self, days: int, *, mode: str | None = None, tz: str | None = None) -> HistoryCalendar:
        """Даты истории из `days` дней, заканчивающейся последним уже «закрываемым» днём."""
        last = last_closable_date(self.now, mode or self.mode, tz or self.tz)
        return HistoryCalendar(last - timedelta(days=days - 1), last)

    def slot(self, report_date: date) -> datetime:
        return slot_for(report_date, self.mode, self.checklist_time, self.tz)

    def deadline(self, report_date: date) -> datetime:
        return deadline_for(report_date, self.mode, self.tz)

    # --- профиль и назначения ----------------------------------------------------------------------------

    async def onboard(
        self, at: datetime, *, mode: str = MORNING, checklist_time: time = DEMO_CHECKLIST_TIME, tz: str = DEMO_TIMEZONE,
        levels: dict[str, dict[str, Any]] | None = None, start_date: date, reminders: bool = True,
        goal_long: str = "Больше энергии и спокойный режим", goal_short: str = "Закрепить базовые привычки",
    ) -> UserProfile:
        """Профиль «после онбординга»: настройки, назначения по уровням, событие `onboarding_completed`.

        `levels` — {ключ уровня: параметры карточки} (как в tests/factories.add_assignment: frequency, days,
        already_doing, params, prep_done, starts_program_week). `start_date` — отчётная дата первого чек-листа.
        """
        self.mode, self.checklist_time, self.tz = mode, checklist_time, tz
        profile = await self.session.get(UserProfile, self.user_id, populate_existing=True)
        if profile is None:
            raise DemoError("У ученика нет профиля: сначала сброс.")
        profile.timezone, profile.checklist_mode, profile.checklist_time = tz, mode, checklist_time
        profile.reminders_enabled = reminders
        profile.goal_long, profile.goal_short = goal_long, goal_short
        for key, opts in (DEMO_LEVELS if levels is None else levels).items():
            await self.add_assignment(at, key, **opts)
        profile.onboarding_completed_at = at
        profile.onboarding_step = "done"
        profile.program_start_date = start_date
        await record_event(self.session, user_id=self.user_id, kind="onboarding_completed",
                           event_key=f"onboarding_completed:{self.user_id}", occurred_at=at,
                           payload={"program_start_date": start_date.isoformat()})
        await self.session.flush()
        return profile

    async def add_assignment(self, at: datetime, level_key: str, **opts: Any):
        """Назначение через сервисные функции карточки (то же, что делает человек кнопками)."""
        session = self.session
        level = await session.scalar(select(Level).where(Level.key == level_key))
        if level is None:
            raise DemoError(f"Нет уровня {level_key}: загрузите каталог (natrium seed).")
        a = await asg.create_setup_assignment(session, self.user_id, level)
        if a.setup_step == "variant":
            await asg.choose_variant(session, a, opts.get("variant", MAIN_VARIANT))
        if opts.get("already_doing"):
            await asg.mark_already_doing(session, a)
        await self._fill_card(a, at, opts)
        await asg.activate_assignment(session, a, now=at, starts_program_week=opts.get("starts_program_week", 1))
        return a

    async def _fill_card(self, a, at: datetime, opts: dict[str, Any]) -> None:
        session = self.session
        while a.setup_step == "frequency":
            options = asg.frequency_options(a)
            weekly_default = len(opts["days"]) if a.level_snapshot["cadence"] == "weekly" and "days" in opts else None
            await asg.choose_frequency(session, a, opts.get("frequency", weekly_default or options[-1]))
        if a.setup_step == "days":
            default_days = range(asg.week_target(a)) if a.level_snapshot["cadence"] == "weekly" else range(7)
            wanted = set(opts.get("days", default_days))
            for day in sorted(wanted.symmetric_difference(a.planned_weekdays or [])):
                await asg.toggle_day(session, a, day)
            await asg.confirm_days(session, a)
        while a.setup_step == "params":
            param = asg.missing_required_params(a)[0]
            await asg.set_param(session, a, param["key"], opts.get("params", {}).get(param["key"], time(7, 0)))
        if a.setup_step == "prep":
            await asg.answer_prep_step(session, a, done=opts.get("prep_done", False), now=at)

    # --- доступ ------------------------------------------------------------------------------------------

    def _key(self) -> str:
        self._grants += 1
        return f"demo-grant-{self.user_id:06d}-{self._grants:02d}"

    async def grant(self, at: datetime, days: int = DEMO_ACCESS_DAYS) -> GrantResult:
        """`grant_access` в виртуальный момент `at`; ключ запроса детерминирован, admin_id пуст."""
        return await grant_access(self.session, user_id=self.user_id, request_key=self._key(), now=at, days=days)

    async def grant_covering(self, at: datetime, *, through: datetime, days: int = DEMO_ACCESS_DAYS) -> None:
        """Первый период с `at`, затем продления «как у админа» (за минуту до конца), пока доступ не дойдёт до `through`."""
        result = await self.grant(at, days)
        end = result.period.ends_at
        while end < through:
            when = min(end - timedelta(minutes=1), self.now)
            end = (await self.grant(when, days)).period.ends_at

    # --- дни и недели ------------------------------------------------------------------------------------

    @staticmethod
    def _action_for(line: ChecklistLine, action: str | None) -> str | None:
        if action == "d" and line.kind == "weekly_offplan":
            return "e"
        if action == "n" and line.kind == "weekly_planned":
            return "f"  # «не сегодня» у недельной строки не бывает: в запланированный день это «не вышло»
        if action is not None and action not in ALLOWED_ACTIONS[line.kind]:
            return None  # внеплановая недельная строка необязательна: остаётся пустой
        return action

    async def play_day(
        self, report_date: date, marks: Marks = None, *, close: bool = True, workout_type: str | None = None,
    ) -> Checklist:
        """Один день: выдача в слот, «доставлено», отметки, закрытие в дедлайн (+ закрытие недели).

        marks — {направление: действие d|n|p|f|e} или функция (строка) → действие/None; без отметки строка остаётся
        пустой и при закрытии станет «пропущено» (missed). close=False оставляет день незакрытым — его закроет
        реальный тик (дедлайн уже должен наступить к `now`, иначе день остаётся «текущим» и доставляется тиком).
        """
        session = self.session
        slot, deadline = self.slot(report_date), self.deadline(report_date)
        cl = await issue_checklist(session, self.user_id, now=slot)
        if cl is None:
            raise DemoError(f"Чек-лист за {report_date} не выдан (нет доступа в слот или не тот день).")
        if cl.report_date != report_date:
            raise DemoError(f"Выдан чек-лист за {cl.report_date}, ожидался {report_date}.")
        current = deadline > self.now  # день ещё идёт: его доставит реальный планировщик, истории в чате нет
        if not current and cl.delivery_state == "pending":
            cl.delivery_state, cl.sent_at, cl.message_id = "sent", slot, None
            cl.delivery_attempts, cl.next_attempt_at, cl.last_error = 1, None, None
            cl.reminder_state = "skipped"  # напоминание в истории не нужно
        lines = list((await session.scalars(
            select(ChecklistLine).where(ChecklistLine.checklist_id == cl.id).order_by(ChecklistLine.position)
            .execution_options(populate_existing=True))).all())
        step = 0
        for line in lines:
            action = marks(line) if callable(marks) else (marks or {}).get(line.direction_code)
            action = self._action_for(line, action)
            if action is None:
                continue
            step += 1
            at = min(slot + MARK_STEP * step, deadline - timedelta(minutes=1), self.now - timedelta(seconds=1))
            selected_type = None
            if workout_type is not None and line.direction_code == "activity" and action in ("d", "e"):
                assignment = await session.get(Assignment, line.assignment_id)
                if assignment is not None and typed_workouts(assignment):
                    selected_type = workout_type
            result = await mark_line(
                session, user_id=self.user_id, line_id=line.id, action=action, now=at, workout_type=selected_type,
            )
            if result.status != "ok":
                raise DemoError(f"Отметка {action} в строке {line.id} не принята: {result.status}.")
        await session.refresh(cl)
        if cl.summary_state == "sending":  # итог дня в истории не отправляется
            cl.summary_state, cl.summary_sent_at = "sent", cl.completed_at
        if close and not current:
            await close_checklist(session, cl.id, now=deadline)
            await close_due_weeks_detailed(session, self.user_id, deadline)
            self.last_close_at = deadline
        await session.flush()
        return cl

    async def play_week(
        self, first_report: date, done: dict[str, int] | None = None, *, rest: str | None = "n", days: int = 7,
        close_last: bool = True, workout_types: tuple[str, ...] = (),
    ) -> list[Checklist]:
        """Неделя из `days` дней. done={направление: сколько раз «сделано»} — первые N дней по направлению, на
        остальных дням — действие `rest` («не сегодня» по умолчанию; None — не отмечать, станет missed).
        close_last=False оставляет последний день незакрытым (его закроет тик).
        workout_types задаёт тип отметки активности по отчётным дням недели."""
        left = dict(done or {})
        issued: list[Checklist] = []
        for i in range(days):
            def decide(line: ChecklistLine) -> str | None:
                if left.get(line.direction_code, 0) > 0:
                    left[line.direction_code] -= 1
                    return "d"
                return rest

            issued.append(await self.play_day(
                first_report + timedelta(days=i), decide, close=close_last or i < days - 1,
                workout_type=workout_types[i] if i < len(workout_types) else None,
            ))
        return issued

    # --- ответы на карточки и предложения --------------------------------------------------------------

    async def complete_card(
        self, at: datetime, assignment_id: int, *, already_doing: bool = False, frequency: int | None = None,
        days: list[int] | None = None, params: dict[str, time] | None = None, prep_done: bool = False,
        variant: str = MAIN_VARIANT,
    ):
        """Завершает карточку нового уровня (как хендлер) в момент `at`; возвращает FinishResult."""
        session = self.session
        a = await asg.get_owned_setup(session, self.user_id, assignment_id)
        if a.setup_step == "variant":
            await asg.choose_variant(session, a, variant)
        if already_doing:
            await asg.mark_already_doing(session, a)
        opts: dict[str, Any] = {"params": params or {}, "prep_done": prep_done}
        if frequency is not None:
            opts["frequency"] = frequency
        if days is not None:  # дни можно задать и на шаге частоты: они применятся после выбора частоты
            opts["days"] = list(days)
        await self._fill_card(a, at, opts)
        return await asg.finish_card(session, a, now=at)

    async def answer_offer(self, at: datetime, offer_id: int, option: str):
        return await answer_offer(self.session, self.user_id, offer_id, option, at)

    async def answer_habit_check(self, at: datetime, check_id: int, answer: str):
        return await answer_habit_check(self.session, self.user_id, check_id, answer, at)

    # --- поиск строк истории (для ответов на проверки и предложения) -------------------------------------

    async def habit_checks(self, program_week: int | None = None) -> list[HabitCheck]:
        where = [HabitCheck.user_id == self.user_id]
        if program_week is not None:
            where.append(HabitCheck.program_week == program_week)
        return list((await self.session.scalars(
            select(HabitCheck).where(*where).order_by(HabitCheck.id).execution_options(populate_existing=True))).all())

    async def offers(self, kind: str | None = None) -> list[ProgressOffer]:
        where = [ProgressOffer.user_id == self.user_id]
        if kind is not None:
            where.append(ProgressOffer.kind == kind)
        return list((await self.session.scalars(
            select(ProgressOffer).where(*where).order_by(ProgressOffer.id).execution_options(populate_existing=True)
        )).all())

    async def setup_card(self, direction: str) -> Assignment:
        """Карточка нового уровня (status=setup) в направлении: её создал чек-поинт."""
        card = await self.session.scalar(
            select(Assignment).where(Assignment.user_id == self.user_id, Assignment.direction_code == direction,
                                     Assignment.status == "setup").execution_options(populate_existing=True))
        if card is None:
            raise DemoError(f"В направлении {direction} нет карточки нового уровня: чек-поинт не случился.")
        return card

    # --- завершение --------------------------------------------------------------------------------------

    async def finish(self) -> RebuildReport:
        """Сообщения истории не уходят в чат; награды пересобираются тихо (серия, очки, достижения согласованы).

        Карточки «Зачем / Как / Глубже» за уже прожитые (доставленные) дни истории ставятся тем же сервисом, что у
        планировщика, и помечаются историческими вместе с остальной очередью. Иначе первый реальный тик дослал бы
        карточку последнего дня истории (например, «Глубже» 7-го дня) поверх события сценария.
        """
        await self.session.flush()
        await queue_user_content(self.session, self.user_id, self.now, self.settings)
        await self.session.execute(
            update(BotOutbox).where(
                BotOutbox.user_id == self.user_id, BotOutbox.kind != REPORT_KIND, BotOutbox.state == "pending",
            )
            .values(state="sent", sent_at=func.least(BotOutbox.not_before, self.now), last_error=HISTORY_NOTE)
        )
        report = await rebuild_rewards(self.session, self.user_id, self.now)
        await self.session.flush()
        return report


async def load_user(session: AsyncSession, user_id: int) -> TelegramUser:
    user = await session.get(TelegramUser, user_id)
    if user is None:
        raise DemoError(f"Ученик {user_id} не найден.")
    return user
