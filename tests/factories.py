"""Фабрики для тестов этапа 02: мир (бот, диспетчер, планировщик) и пользователь «после онбординга»."""

import hmac
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from natrium import diary_api
from natrium.bot.app import build_dispatcher
from natrium.bot.scheduler import ChecklistScheduler
from natrium.clock import FixedClock
from natrium.config import Settings
from natrium.models import Checklist, ChecklistLine, Level, UserProfile
from natrium.services import assignments as asg
from natrium.services.access import active_period, open_period
from natrium.services.catalog import seed_catalog
from natrium.services.events import record_event
from natrium.services.level_variants import MAIN_VARIANT
from natrium.services.schedule import MORNING, first_report_date
from natrium.services.users import TelegramIdentity, register_user
from tests.telegram import RecordingSession, callback_update, command_update, make_bot, tg_user

DEFAULT_LEVELS: dict[str, dict[str, Any]] = {
    "nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {},
}


def msk(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0, tz: str = "Europe/Moscow"):
    """Локальный момент → aware datetime (сравнивается с UTC корректно)."""
    return datetime(year, month, day, hour, minute, second, tzinfo=ZoneInfo(tz))


@dataclass
class World:
    session_factory: Any
    clock: FixedClock
    settings: Settings
    bot: Bot
    rec: RecordingSession
    dp: Dispatcher
    scheduler: ChecklistScheduler

    def new_scheduler(self) -> ChecklistScheduler:
        """Как после перезапуска процесса."""
        return ChecklistScheduler(self.bot, self.session_factory, self.clock, self.settings)

    async def tick(self, at: datetime | None = None) -> None:
        if at is not None:
            self.clock.set(at)
        await self.scheduler.tick()

    async def press(self, data: str, telegram_id: int = 777, message_id: int = 500, markup=None) -> None:
        await self.dp.feed_update(self.bot, callback_update(data, tg_user(telegram_id), message_id, markup))

    async def command(self, text: str, telegram_id: int = 777) -> None:
        await self.dp.feed_update(self.bot, command_update(text, tg_user(telegram_id)))

    def sends(self, chat_id: int | None = None) -> list[SendMessage]:
        calls = self.rec.sent(SendMessage)
        return [c for c in calls if chat_id is None or c.chat_id == chat_id]

    async def checklists(self, user_id: int) -> list[Checklist]:
        async with self.session_factory() as s:
            return list((await s.scalars(
                select(Checklist).where(Checklist.user_id == user_id).order_by(Checklist.report_date)
            )).all())

    async def lines(self, checklist_id: int) -> list[ChecklistLine]:
        async with self.session_factory() as s:
            return list((await s.scalars(
                select(ChecklistLine).where(ChecklistLine.checklist_id == checklist_id).order_by(ChecklistLine.position)
            )).all())

    async def checklist(self, user_id: int, report_date: date) -> Checklist | None:
        return next((c for c in await self.checklists(user_id) if c.report_date == report_date), None)


async def make_world(session_factory, clock, settings) -> World:
    async with session_factory() as s:
        await seed_catalog(s)
        await s.commit()
    bot, rec = make_bot()
    dp = build_dispatcher(session_factory, clock, settings)
    return World(session_factory, clock, settings, bot, rec, dp, ChecklistScheduler(bot, session_factory, clock, settings))


async def add_assignment(session, user_id: int, level_key: str, *, now: datetime, **opts: Any):
    """Назначение через сервисные функции карточки: frequency, days, already_doing, params, prep_done."""
    level = await session.scalar(select(Level).where(Level.key == level_key))
    a = await asg.create_setup_assignment(session, user_id, level)
    if a.setup_step == "variant":
        await asg.choose_variant(session, a, opts.get("variant", MAIN_VARIANT))
    if opts.get("already_doing"):
        await asg.mark_already_doing(session, a)
    if a.setup_step == "frequency":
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
        await asg.answer_prep_step(session, a, done=opts.get("prep_done", False), now=now)
    await asg.activate_assignment(session, a, now=now, starts_program_week=opts.get("starts_program_week", 1))
    return a


async def give_access(session, user_id: int, *, now: datetime, days: int | None = 28):
    """Доступ без сообщений и журнала: период с now на days суток, days=None — бессрочно."""
    return await open_period(session, user_id, starts_at=now, ends_at=None if days is None else now + timedelta(days=days))


async def renew_access(session, user_id: int, *, now: datetime, days: int = 28):
    """Действующий срок отодвигается на days суток, а без доступа открывается новый период с now."""
    period = await active_period(session, user_id, now)
    if period is None:
        return await give_access(session, user_id, now=now, days=days)
    if period.ends_at is not None:
        period.ends_at += timedelta(days=days)
        await session.flush()
    return period


async def create_user(
    world: World,
    *,
    telegram_id: int = 777,
    tz: str = "Europe/Moscow",
    mode: str = MORNING,
    checklist_time: time = time(8, 30),
    levels: dict[str, dict[str, Any]] | None = None,
    start_date: date | None = None,
    access_days: int | None = 28,
    reminders: bool = True,
    onboarded: bool = True,
) -> int:
    """Пользователь «после онбординга»: профиль, доступ, назначения. Время берётся из world.clock."""
    now = world.clock.now()
    async with world.session_factory() as s:
        user, _ = await register_user(
            s, TelegramIdentity(telegram_id=telegram_id, username="anya_test", first_name="Аня"),
            now=now, default_timezone=tz,
        )
        profile = await s.get(UserProfile, user.id)
        profile.timezone = tz
        profile.checklist_mode = mode
        profile.checklist_time = checklist_time
        profile.reminders_enabled = reminders
        if access_days:
            await give_access(s, user.id, now=now, days=access_days)
        for key, opts in (DEFAULT_LEVELS if levels is None else levels).items():
            await add_assignment(s, user.id, key, now=now, **opts)
        if onboarded:
            profile.onboarding_completed_at = now
            profile.onboarding_step = "done"
            profile.program_start_date = start_date or first_report_date(now, mode, checklist_time, tz)
            await record_event(s, user_id=user.id, kind="onboarding_completed",
                               event_key=f"onboarding_completed:{user.id}", occurred_at=now)
        await s.commit()
        return user.id


def slot_of(report_date: date, mode: str, checklist_time: time, tz: str = "Europe/Moscow") -> datetime:
    from natrium.services.schedule import slot_for

    return slot_for(report_date, mode, checklist_time, tz)



# --- этап 03: прогрессия ------------------------------------------------------------------------------------

async def mark(
    world: World, uid: int, line_id: int, action: str, now: datetime | None = None, *, workout_type: str | None = None,
):
    """Отметка через сервис (как нажатие кнопки) с коммитом."""
    from natrium.services.checklists import mark_line

    async with world.session_factory() as s:
        result = await mark_line(
            s, user_id=uid, line_id=line_id, action=action, now=now or world.clock.now(), workout_type=workout_type,
        )
        await s.commit()
    return result


async def play_week(
    world: World, uid: int, first_report: date, done: dict[str, int] | None = None, *,
    mode: str = MORNING, at: time = time(8, 30), close: bool = True, days: int = 7, tz: str = "Europe/Moscow",
    workout_types: tuple[str, ...] = (),
) -> list[Checklist]:
    """Одна программная неделя: выдача 7 чек-листов в слоты и отметки «сделано» (первые N раз по направлению).

    done: {направление: сколько раз отметить}. Неделя закрывается тиком в момент дедлайна последнего дня
    (close=True). workout_types задаёт тип отметки активности по отчётным дням недели.
    """
    left = dict(done or {})
    issued: list[Checklist] = []
    for i in range(days):
        report = first_report + timedelta(days=i)
        await world.tick(slot_of(report, mode, at, tz))
        cl = await world.checklist(uid, report)
        if cl is None:
            continue
        issued.append(cl)
        for line in await world.lines(cl.id):
            if left.get(line.direction_code, 0) > 0 and line.answer is None:
                action = "e" if line.kind == "weekly_offplan" else "d"
                workout_type = workout_types[i] if line.direction_code == "activity" and i < len(workout_types) else None
                result = await mark(world, uid, line.id, action, workout_type=workout_type)
                if result.status == "ok":
                    left[line.direction_code] -= 1
    if close and issued:
        await world.tick(issued[-1].deadline_at)
    return issued


async def complete_card(
    world: World, assignment_id: int, *, already_doing: bool = False, frequency: int | None = None,
    days: list[int] | None = None, params: dict[str, time] | None = None, prep_done: bool = False,
    variant: str = MAIN_VARIANT,
):
    """Завершает карточку нового уровня сервисными функциями (как хендлер) и возвращает FinishResult."""
    async with world.session_factory() as s:
        a = await asg.get_owned_setup(s, (await s.get(asg.Assignment, assignment_id)).user_id, assignment_id)
        if a.setup_step == "variant":
            await asg.choose_variant(s, a, variant)
        if already_doing:
            await asg.mark_already_doing(s, a)
        if a.setup_step == "frequency":
            options = asg.frequency_options(a)
            await asg.choose_frequency(s, a, frequency or options[-1])
        if a.setup_step == "days":
            need = asg.week_target(a)
            wanted = set(days if days is not None else (range(need) if a.level_snapshot["cadence"] == "weekly"
                                                         else range(7)))
            for day in sorted(wanted.symmetric_difference(a.planned_weekdays or [])):
                await asg.toggle_day(s, a, day)
            await asg.confirm_days(s, a)
        while a.setup_step == "params":
            param = asg.missing_required_params(a)[0]
            await asg.set_param(s, a, param["key"], (params or {}).get(param["key"], time(7, 0)))
        if a.setup_step == "prep":
            await asg.answer_prep_step(s, a, done=prep_done, now=world.clock.now())
        result = await asg.finish_card(s, a, now=world.clock.now())
        await s.commit()
        return result


async def db_all(world: World, model, *where, order=None):
    async with world.session_factory() as s:
        stmt = select(model).where(*where)
        if order is not None:
            stmt = stmt.order_by(order)
        return list((await s.scalars(stmt.execution_options(populate_existing=True))).all())


async def assignments_of(world: World, uid: int, *statuses: str, direction: str | None = None):
    from natrium.models import Assignment

    where = [Assignment.user_id == uid]
    if statuses:
        where.append(Assignment.status.in_(statuses))
    if direction:
        where.append(Assignment.direction_code == direction)
    return await db_all(world, Assignment, *where, order=Assignment.id)


async def assert_single_active(world: World, uid: int) -> None:
    """Инвариант: в направлении не больше одного active (и не больше одного deferred / ожидающего)."""
    from collections import Counter

    from natrium.models import Assignment

    rows = await db_all(world, Assignment, Assignment.user_id == uid)
    for status in ("active", "deferred"):
        counts = Counter(a.direction_code for a in rows if a.status == status)
        assert all(n == 1 for n in counts.values()), (status, counts)
    nxt = Counter(a.direction_code for a in rows if a.status in ("setup", "scheduled"))
    assert all(n == 1 for n in nxt.values()), nxt


async def events_of(world: World, kind: str | None = None):
    from natrium.models import UserEvent

    where = [UserEvent.kind == kind] if kind else []
    return await db_all(world, UserEvent, *where, order=UserEvent.id)


async def outbox_of(world: World, kind: str | None = None):
    from natrium.models import BotOutbox

    where = [BotOutbox.kind == kind] if kind else []
    return await db_all(world, BotOutbox, *where, order=BotOutbox.id)


async def flow_outbox(world: World):
    """Очередь этапа 03: итоги недель и предложения (без карточек контента и достижений этапа 04)."""
    rows = await outbox_of(world)
    return [m for m in rows if m.kind in ("week_summary", "offer", "checkpoint", "habit_checks")]


def callbacks_of(markup) -> list[str]:
    return [b.callback_data for row in (markup.inline_keyboard if markup else []) for b in row]


TOKEN = "12345:fake-test-token"
HABITS = "/api/habits"


def authorization(telegram_id, at, token=TOKEN):
    fields = {
        "auth_date": str(int(at.timestamp())),
        "query_id": "test-query",
        "signature": "signed-field",
        "user": json.dumps({"id": telegram_id, "first_name": "Тест"}, ensure_ascii=False),
    }
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
    return {"Authorization": "tma " + urlencode({
        **fields, "hash": hmac.digest(secret, check.encode(), "sha256").hex(),
    })}


@asynccontextmanager
async def habit_client(world, dist, monkeypatch):
    monkeypatch.setattr(diary_api, "make_bot", lambda *_args, **_kwargs: world.bot)
    app = diary_api.create_app(dist)
    app.state.settings = world.settings.model_copy(update={"bot_token": SecretStr(TOKEN)})
    app.state.clock = world.clock
    app.state.sessions = world.session_factory
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


def screen(response):
    assert response.status_code == 200, response.text
    return response.json()


def actions(data):
    return [action for card in data["cards"] for action in card.get("actions", [])]


def field(data):
    [result] = [card["field"] for card in data["cards"] if "field" in card]
    return result


async def open_page(client, headers, page, target=None):
    params = {"page": page}
    if target is not None:
        params["target"] = target
    return screen(await client.get(HABITS, headers=headers, params=params))


async def submit(client, headers, data, *, label=None, value=None):
    if label is None:
        token = field(data)["action"]
    else:
        [token] = [action["action"] for action in actions(data) if action["label"] == label]
    payload = {"action": token}
    if value is not None:
        payload["value"] = value
    return screen(await client.post(HABITS, headers=headers, json=payload))


# Synthetic rows for testing cleanup and compatibility with existing data.
PER100 = {"kcal": 350, "protein": 12, "fat": 6, "carbs": 60}
FOOD = {"name": "Овсянка", "grams": 120, "per100": PER100}
GOALS = {"kcal": 2100, "protein": 110, "fat": 70, "carbs": 250}


def item(food=FOOD, *, source="manual", estimated=False):
    return {**food, "id": str(uuid4()), "source": source, "estimated": estimated}


PROFILE = {
    "sex": "male", "age": 30, "height_cm": 183, "weight_kg": 78,
    "steps": "moderate", "workouts_per_week": 3, "workout_minutes": 75, "goal": "maintain",
}
