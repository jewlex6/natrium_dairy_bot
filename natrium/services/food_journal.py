"""Дневник питания: доступ, записи и объявление об открытии. Общая логика бота и Mini App.

Коммит — на вызывающем. Запись идёт под lock_telegram_user.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.keyboards import habit_menu
from natrium.models import Assignment, BotOutbox, Level, UserProfile
from natrium.models.food_journal import FoodJournalEntry
from natrium.seed.app_texts import DEFAULTS
from natrium.services import path
from natrium.services.app_texts import DEFAULT_LABELS, Labels
from natrium.services.access import get_access_status
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.schedule import local_today
from natrium.services.texts import MONTHS_GENITIVE
from natrium.services.users import lock_telegram_user

BENEFIT = DEFAULTS["app.diary.benefit"]
LEVEL_KEY = "nutrition.food_diary"
MEALS = {
    "breakfast": ("🍳", "Завтрак"), "lunch": ("🍲", "Обед"), "dinner": ("🌙", "Ужин"), "snack": ("🍎", "Перекус"),
}
UNSET_MEAL = ("❔", "Приём не выбран")
WEEKDAY_NAMES = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
OPEN_KIND = "food_journal_open"
OPEN_TEXT = (
    "🍽 <b>Открылся дневник питания!</b>\n\n"
    "Пришли в этот чат фото еды, можно с подписью, что в тарелке. Я спрошу, какой это приём пищи: завтрак, обед, "
    "ужин или перекус. Записи за день открываются кнопкой «🍽 Дневник питания».\n\n"
    "Попробуй прямо сейчас: пришли фото."
)


def meal_info(meal: str | None) -> tuple[str, str]:
    return MEALS.get(meal or "", UNSET_MEAL)


def meal_label(meal: str | None) -> str:
    return " ".join(meal_info(meal))


def short_date(day: date) -> str:
    return f"{day.day} {MONTHS_GENITIVE[day.month - 1]}"


def day_label(day: date, today: date, t: Labels = DEFAULT_LABELS) -> str:
    if day == today:
        return t("app.diary.today")
    if day == today - timedelta(days=1):
        return t("app.diary.yesterday")
    return WEEKDAY_NAMES[day.weekday()]


def entry_time(entry: FoodJournalEntry, tz: str) -> str:
    return f"{entry.eaten_at.astimezone(ZoneInfo(tz)):%H:%M}"


# --- доступ -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Access:
    state: Literal["no_access", "locked", "open"]
    timezone: str = "Europe/Moscow"
    onboarded: bool = False
    reason: Literal["level", "setup", "scheduled"] = "level"
    level: int | None = None  # номер уровня дневника среди уровней питания; None — уровень отключён
    current: int = 0
    total: int = 0
    week: int | None = None  # с какой недели начнётся (reason == "scheduled")

    @property
    def is_open(self) -> bool:
        return self.state == "open"

    def locked_reason(self, *, numbered: bool = True, t: Labels = DEFAULT_LABELS) -> list[str]:
        """Почему закрыто: строки для экранов бота и Mini App (без разметки).

        numbered=False — номера уровней экран показывает сам, в тексте они не повторяются.
        """
        if self.reason == "setup":
            lines = [t("app.diary.why_setup")]
        elif self.reason == "scheduled":
            lines = [t("app.diary.why_week", week=self.week)]
        elif self.level is None:
            lines = [t("app.diary.why_later")]
        elif numbered:
            lines = [
                t("app.diary.why_level", level=self.level),
                t("app.diary.why_current", current=self.current, total=self.total),
            ]
        else:
            lines = []
        lines.append(t("app.diary.benefit"))
        if not self.onboarded:
            lines.append(t("app.diary.why_onboarding"))
        return lines


async def get_access(session: AsyncSession, user_id: int, now: datetime) -> Access:
    profile = await session.get(UserProfile, user_id, populate_existing=True)
    tz = profile.timezone if profile is not None else "Europe/Moscow"
    onboarded = profile is not None and profile.onboarding_completed_at is not None
    if not (await get_access_status(session, user_id, now=now)).is_active:
        return Access("no_access", tz, onboarded)
    assignments = list((await session.scalars(
        select(Assignment).where(
            Assignment.user_id == user_id, Assignment.level_snapshot["key"].astext == LEVEL_KEY,
        ).execution_options(populate_existing=True)
    )).all())
    statuses = {a.status for a in assignments}
    if onboarded and statuses & {"active", "closed", "deferred"}:
        return Access("open", tz, onboarded)
    nutrition = next(d for d in await path.direction_paths(session, user_id) if d.code == "nutrition")
    position = await session.scalar(select(Level.position).where(Level.key == LEVEL_KEY, Level.is_active.is_(True)))
    number = next((i for i, lv in enumerate(nutrition.levels, 1) if lv.position == position), None)
    # Уровень дневника переставили ниже текущего: ученик это место уже прошёл, назначения у него не будет.
    if onboarded and number is not None and (nutrition.maintenance or nutrition.current_index > number):
        return Access("open", tz, onboarded)
    reason, week = "level", None
    if "setup" in statuses and onboarded:
        reason = "setup"
    elif scheduled := next((a for a in assignments if a.status == "scheduled"), None):
        reason, week = "scheduled", scheduled.starts_program_week
    return Access("locked", tz, onboarded, reason, number, nutrition.current_index, nutrition.total, week)


# --- записи -----------------------------------------------------------------------------------------

async def get_entry(session: AsyncSession, user_id: int, message_id: int) -> FoodJournalEntry | None:
    return await session.get(FoodJournalEntry, (user_id, message_id), populate_existing=True)


async def find_entry(
    session: AsyncSession, user_id: int, message_id: int, media_group_id: str | None,
) -> FoodJournalEntry | None:
    """Запись по сообщению с фото: своя или общая запись альбома."""
    if media_group_id:
        entry = await session.scalar(select(FoodJournalEntry).where(
            FoodJournalEntry.user_id == user_id, FoodJournalEntry.media_group_id == media_group_id,
        ).limit(1).execution_options(populate_existing=True))
        if entry is not None:
            return entry
    return await get_entry(session, user_id, message_id)


async def add_entry(
    session: AsyncSession, *, user_id: int, message_id: int, sent_at: datetime, timezone: str,
    body: str | None = None, photo_id: str | None = None, media_group_id: str | None = None,
) -> tuple[FoodJournalEntry, bool]:
    """(запись, создана ли). Повтор апдейта и следующее фото альбома новую запись не создают."""
    await lock_telegram_user(session, user_id)
    entry = await find_entry(session, user_id, message_id, media_group_id)
    if entry is not None:
        if media_group_id and entry.media_group_id == media_group_id:
            if photo_id and message_id not in entry.photo_message_ids:
                # Апдейты альбома обрабатываются вразнобой: порядок фото — по номерам сообщений.
                photos = sorted([*zip(entry.photo_message_ids, entry.photo_ids), (message_id, photo_id)])
                entry.photo_message_ids = [number for number, _ in photos]
                entry.photo_ids = [file_id for _, file_id in photos]
            entry.body = entry.body or body
            await session.flush()
        return entry, False
    entry = FoodJournalEntry(
        user_id=user_id, message_id=message_id, report_date=local_today(sent_at, timezone), eaten_at=sent_at,
        media_group_id=media_group_id, photo_ids=[photo_id] if photo_id else [],
        photo_message_ids=[message_id] if photo_id else [], body=body,
    )
    session.add(entry)
    await session.flush()
    return entry, True


async def set_meal(session: AsyncSession, user_id: int, message_id: int, meal: str) -> FoodJournalEntry | None:
    await lock_telegram_user(session, user_id)
    entry = await get_entry(session, user_id, message_id)
    if entry is None or meal not in MEALS:
        return None
    entry.meal = meal
    await session.flush()
    return entry


async def delete_entry(session: AsyncSession, user_id: int, message_id: int) -> FoodJournalEntry | None:
    await lock_telegram_user(session, user_id)
    entry = await get_entry(session, user_id, message_id)
    if entry is not None:
        await session.delete(entry)
        await session.flush()
    return entry


async def edit_caption(
    session: AsyncSession, user_id: int, message_id: int, media_group_id: str | None, body: str | None,
) -> None:
    await lock_telegram_user(session, user_id)
    entry = await find_entry(session, user_id, message_id, media_group_id)
    if entry is None or not entry.photo_ids:
        return
    # Пустая подпись у одного из фото альбома не стирает подпись, пришедшую с другим.
    if body or media_group_id is None:
        entry.body = body
        await session.flush()


async def attach_caption(
    session: AsyncSession, user_id: int, body: str, sent_at: datetime, *, window: timedelta = timedelta(minutes=30),
) -> FoodJournalEntry | None:
    """Последняя запись — фото без подписи не старше window: текст становится её подписью."""
    await lock_telegram_user(session, user_id)
    entry = await caption_target(session, user_id, sent_at, window=window)
    if entry is not None:
        entry.body = body
        await session.flush()
    return entry


async def caption_target(
    session: AsyncSession, user_id: int, sent_at: datetime, *, window: timedelta = timedelta(minutes=30),
) -> FoodJournalEntry | None:
    entry = await session.scalar(
        select(FoodJournalEntry).where(FoodJournalEntry.user_id == user_id)
        .order_by(FoodJournalEntry.eaten_at.desc(), FoodJournalEntry.message_id.desc()).limit(1)
        .execution_options(populate_existing=True)
    )
    if entry is None or entry.body or not entry.photo_ids or not timedelta() <= sent_at - entry.eaten_at <= window:
        return None
    return entry


async def day_entries(session: AsyncSession, user_id: int, day: date) -> list[FoodJournalEntry]:
    return list((await session.scalars(
        select(FoodJournalEntry).where(FoodJournalEntry.user_id == user_id, FoodJournalEntry.report_date == day)
        .order_by(FoodJournalEntry.eaten_at, FoodJournalEntry.message_id).execution_options(populate_existing=True)
    )).all())


async def neighbor_days(session: AsyncSession, user_id: int, day: date, today: date) -> tuple[date | None, date | None]:
    """Ближайшие дни с записями до и после day; после последнего такого дня идёт сегодня."""
    mine = FoodJournalEntry.user_id == user_id
    previous = await session.scalar(
        select(func.max(FoodJournalEntry.report_date)).where(mine, FoodJournalEntry.report_date < day))
    following = await session.scalar(select(func.min(FoodJournalEntry.report_date)).where(
        mine, FoodJournalEntry.report_date > day, FoodJournalEntry.report_date <= today))
    return previous, following or (today if day < today else None)


# --- объявление об открытии ---------------------------------------------------------------------------

async def announce_open(
    session: AsyncSession, user_id: int, now: datetime, *, immediate: bool = False, repeat: bool = False,
    redraw_checklist_ids: Iterable[int] = (),
) -> None:
    """Сообщение об открытии дневника, одно на ученика.

    immediate и repeat нужны демо: без ночного ожидания и повторный показ после уже отправленного.
    Чек-листы из redraw_checklist_ids перерисует отправщик очереди.
    """
    profile = await session.get(UserProfile, user_id)
    assert profile is not None
    ref_key = f"{OPEN_KIND}:{user_id}"
    redraw = list(redraw_checklist_ids)
    values = dict(
        user_id=user_id, kind=OPEN_KIND, body=OPEN_TEXT, reply_markup=habit_menu(),
        not_before=now if immediate else morning_not_before(now, profile.timezone),
        payload={"redraw_checklist_ids": redraw} if redraw else None,
    )
    if await enqueue_message(session, ref_key=ref_key, **values) is not None or not (immediate or repeat):
        return
    row = await session.scalar(select(BotOutbox).where(BotOutbox.ref_key == ref_key).with_for_update()
                               .execution_options(populate_existing=True))
    if row is not None and row.state == "pending":
        row.not_before, row.payload = values["not_before"], values["payload"]
        await session.flush()
    elif repeat:
        await enqueue_message(session, ref_key=f"{ref_key}:{now.timestamp()}", **values)
