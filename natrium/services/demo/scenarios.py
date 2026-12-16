"""Реестр демо-сценариев. Каждый `prepare`: ensure_demo → reset_student → история → finish → запись demo_states.

История строится задним числом от реального «сейчас» так, что ближайший реальный тик планировщика (до 30 с) запускает
событие сценария. Повторный вызов готовит то же состояние (данные ученика сначала удаляются целиком).

Чтобы добавить сценарий (задание B), напиши `async def prepare_x(session, user, now, settings) -> str` на
`HistoryPlayer` и зарегистрируй её в `SCENARIOS` через `register(Scenario(...))`: панель админки и CLI подхватят
сценарий автоматически.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.demo.constants import DEMO_ACCESS_DAYS, DEMO_FUTURE_ACCESS_DAYS
from natrium.services.demo.guard import ensure_demo
from natrium.services.demo.history import HistoryPlayer
from natrium.services.demo.reset import reset_student
from natrium.services.demo.state import set_state

PrepareFn = Callable[[AsyncSession, TelegramUser, datetime, Settings], Awaitable[str]]


@dataclass(frozen=True)
class Scenario:
    key: str  # до 32 символов (demo_states.scenario)
    title: str
    description: str
    expect: str  # что придёт в бот после подготовки (и ближайшего тика)
    prepare: PrepareFn


SCENARIOS: dict[str, Scenario] = {}


def register(scenario: Scenario) -> Scenario:
    SCENARIOS[scenario.key] = scenario
    return scenario


async def begin(session: AsyncSession, user: TelegramUser, now: datetime, settings: Settings) -> HistoryPlayer:
    """Общее начало сценария: страж и сброс ученика до состояния «до /start»."""
    ensure_demo(settings, user)
    await reset_student(session, user.id, now, default_timezone=settings.default_timezone)
    return HistoryPlayer(session, user.id, settings, now=now)


async def conclude(
    session: AsyncSession, user: TelegramUser, scenario: Scenario, player: HistoryPlayer, now: datetime, note: str,
    *, history: bool = True,
) -> str:
    """Конец сценария: `finish` истории (тихая пересборка наград) и запись demo_states."""
    stats = ""
    if history:
        report = await player.finish()
        stats = f" Очки {report.points}, серия {report.streak}."
    message = f"Подготовлен сценарий «{scenario.title}». {note}{stats} Сообщения придут при ближайшем тике (до 30 с)."
    await set_state(session, user.id, now, scenario=scenario.key, prepared_at=now, next_day_requested_at=None,
                    last_note=message)
    return message


# --- общие ряды истории ---------------------------------------------------------------------------------------------

DIRECTIONS = ("nutrition", "sleep", "activity")
# Выполнений за неделю по направлениям (из 7 дней; цель недели — 6). Чередование успеха и промаха: подряд две
# успешные недели в одном направлении дали бы чек-поинт, он нужен только сценарию «week_close».
STAGE_PATTERN = {"nutrition": (5, 6, 5, 6), "sleep": (6, 5, 6, 5), "activity": (4, 6, 5, 7)}


def _access_through(now: datetime) -> datetime:
    return now + timedelta(days=DEMO_FUTURE_ACCESS_DAYS)


# --- 1. Новый ученик ----------------------------------------------------------------------------------------------

async def prepare_new_student(session, user, now, settings) -> str:
    p = await begin(session, user, now, settings)
    await p.grant(now, DEMO_ACCESS_DAYS)
    return await conclude(session, user, NEW_STUDENT, p, now,
                          f"Ученик сброшен до состояния «до /start», доступ выдан на {DEMO_ACCESS_DAYS} дн.", history=False)


NEW_STUDENT = register(Scenario(
    "new_student", "Новый ученик",
    "Сброс до состояния «до /start» и доступ на 28 дней: можно пройти приветствие и три карточки заданий.",
    "Отправьте боту /start: приветствие с кнопками «Начать» и «Как работает бот», затем настройка и три карточки.",
    prepare_new_student,
))


# --- 2. Неделя готова к закрытию (профиль за шаг до чек-поинта) ----------------------------------------------------

async def prepare_week_close(session, user, now, settings) -> str:
    p = await begin(session, user, now, settings)
    cal = p.calendar(14)
    at = p.slot(cal.first) - timedelta(days=1)
    await p.onboard(at, start_date=cal.first)
    await p.grant_covering(at, through=_access_through(now))
    # неделя 1: все направления на цели (6 из 7), последний день — «не сегодня»
    await p.play_week(cal.first, {d: 6 for d in DIRECTIONS})
    # неделя 2: активность 7 из 7 (вторая успешная неделя подряд → чек-поинт), остальные чуть ниже цели;
    # все дни заполнены, последний день не закрыт — его закроет тик
    await p.play_week(cal.first + timedelta(days=7), {"activity": 7, "nutrition": 4, "sleep": 5}, close_last=False)
    return await conclude(session, user, WEEK_CLOSE, p, now, "История: 2 недели, последний день 2-й недели не закрыт.")


WEEK_CLOSE = register(Scenario(
    "week_close", "Неделя готова к закрытию",
    "Две недели истории; активность — вторая успешная неделя подряд, последний день не закрыт (профиль за шаг до чек-поинта).",
    "После тика: итог недели 2, чек-поинт по «Прогулка 20 минут» с кнопкой настройки нового уровня; "
    "в карточке нового уровня — «Уже делаю это» и выбор частоты.",
    prepare_week_close,
))


# --- 3. Истёкший доступ -------------------------------------------------------------------------------------------

async def prepare_expired(session, user, now, settings) -> str:
    p = await begin(session, user, now, settings)
    days = 14
    cal = p.calendar(days)
    # один период ровно на историю: заканчивается через час после слота последнего дня, то есть до `now`
    at = p.slot(cal.last) + timedelta(hours=1) - timedelta(days=days)
    await p.onboard(at, start_date=cal.first)
    await p.grant(at, days)
    await p.play_week(cal.first, {"nutrition": 6, "sleep": 5, "activity": 6})
    await p.play_week(cal.first + timedelta(days=7), {"nutrition": 5, "sleep": 6, "activity": 5})
    return await conclude(session, user, EXPIRED, p, now, "История: 2 недели, доступ закончился после последнего дня.")


EXPIRED = register(Scenario(
    "expired", "Истёкший доступ",
    "Две закрытые недели истории, доступ уже закончился. Новых чек-листов нет, пока доступ не продлён.",
    "Новых чек-листов нет; /start показывает, что доступ закончился. После продления доступа (кнопка в карточке "
    "ученика) и «Следующего дня» придёт чек-лист: день, очки, серия и уровни сохранены.",
    prepare_expired,
))


# --- 4. Конец 4-й недели ------------------------------------------------------------------------------------------

async def prepare_stage_end(session, user, now, settings) -> str:
    p = await begin(session, user, now, settings)
    cal = p.calendar(28)
    at = p.slot(cal.first) - timedelta(days=1)
    await p.onboard(at, start_date=cal.first)
    await p.grant_covering(at, through=_access_through(now))
    for week in range(4):
        done = {d: STAGE_PATTERN[d][week] for d in DIRECTIONS}
        await p.play_week(cal.first + timedelta(days=7 * week), done, close_last=week < 3)
    return await conclude(session, user, STAGE_END, p, now, "История: 4 недели, последний день 4-й недели не закрыт.")


STAGE_END = register(Scenario(
    "stage_end", "Конец 4-й недели",
    "Четыре недели истории, последний день 4-й недели не закрыт: этап завершается на ближайшем тике.",
    "После тика по порядку: итог недели 4 с итогом этапа, картинка итогов этапа (фото), первый вопрос опроса этапа.",
    prepare_stage_end,
))
