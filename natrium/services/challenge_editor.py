"""Мини-челленджи уровней в админке: два места у уровня, правка только изменённых и конфликт по каждому месту.

Пропуск хранится строкой с text NULL: удалённую строку сид вернул бы с заводским текстом.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Level, LevelChallenge
from natrium.services.challenges import DEFAULT_POINTS, MAX_POINTS, WEEKS
from natrium.services.catalog_admin import EditConflict, ValidationFailed

TEXT_LIMIT = 1000  # три челленджа должны помещаться в одно сообщение Telegram


@dataclass(frozen=True)
class Place:
    """Что стоит в месте: text=None — пропуск (очки тогда не значат ничего)."""

    text: str | None = None
    points: int = DEFAULT_POINTS


@dataclass(frozen=True)
class Draft:
    """Место, как оно пришло из формы; points — строка, чтобы вернуть ввод с ошибкой на место."""

    on: bool
    text: str
    points: str

    @property
    def state(self) -> tuple:
        # У пропуска поля спрятаны, их содержимое ничего не меняет.
        return (True, norm(self.text), self.points.strip()) if self.on else (False,)


class PlacesConflict(EditConflict):
    """Часть мест успели изменить; places — какие и что там сейчас."""

    def __init__(self, places: dict[tuple[int, int], Place]) -> None:
        super().__init__()
        self.places = places


def norm(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def saved_draft(place: Place) -> Draft:
    return Draft(place.text is not None, place.text or "", str(place.points))


def clean(draft: Draft) -> tuple[Place | None, dict[str, str]]:
    """Место для записи или ошибки по полям text и points."""
    if not draft.on:
        return Place(), {}
    errors: dict[str, str] = {}
    text = norm(draft.text)
    if not text:
        errors["text"] = "Напиши текст или убери челлендж кнопкой «Убрать»."
    elif len(text) > TEXT_LIMIT:
        errors["text"] = f"Не длиннее {TEXT_LIMIT} символов, сейчас {len(text)}."
    raw = draft.points.strip()
    points = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 6 else 0
    if not 1 <= points <= MAX_POINTS:
        errors["points"] = f"Очки — целое число от 1 до {MAX_POINTS}."
    return (None, errors) if errors else (Place(text, points), {})


async def load_places(session: AsyncSession, level_ids: list[int]) -> dict[tuple[int, int], LevelChallenge]:
    rows = await session.scalars(
        select(LevelChallenge).where(LevelChallenge.level_id.in_(level_ids))
        .execution_options(populate_existing=True))
    return {(row.level_id, row.week): row for row in rows}


def place_of(row: LevelChallenge | None) -> Place:
    return Place() if row is None or row.text is None else Place(row.text, row.points)


def factory_of(row: LevelChallenge | None) -> Place | None:
    seed = row.seed_snapshot if row is not None else None
    return Place(seed["text"], seed["points"]) if seed and seed.get("text") else None


async def challenge_levels(session: AsyncSession, direction: str) -> tuple[list[Level], dict[int, int]]:
    """Уровни страницы и число учеников на них: действующие и те снятые, где ещё кто-то учится."""
    students = dict((await session.execute(
        select(Assignment.level_id, func.count(Assignment.user_id.distinct()))
        .where(Assignment.direction_code == direction, Assignment.status.in_(("active", "scheduled")))
        .group_by(Assignment.level_id))).all())
    levels = await session.scalars(
        select(Level).where(Level.direction_code == direction, Level.is_active | Level.id.in_(list(students)))
        .order_by(Level.position).execution_options(populate_existing=True))
    return list(levels), students


async def empty_places(session: AsyncSession) -> dict[str, int]:
    """Сколько мест в действующих уровнях пустует, по направлениям."""
    filled = dict((await session.execute(
        select(Level.direction_code, func.count(LevelChallenge.id))
        .join(LevelChallenge, LevelChallenge.level_id == Level.id)
        .where(Level.is_active, LevelChallenge.text.is_not(None)).group_by(Level.direction_code))).all())
    levels = (await session.execute(
        select(Level.direction_code, func.count()).where(Level.is_active).group_by(Level.direction_code))).all()
    return {code: count * len(WEEKS) - filled.get(code, 0) for code, count in levels}


async def save_places(
    session: AsyncSession, direction: str, submitted: dict[tuple[int, int], tuple[Draft, Draft]],
) -> list[tuple[int, int]]:
    """submitted — {(уровень, неделя): (ввод, что было на странице)}. Всё или ничего: при исключении нужен rollback.

    Возвращает действительно изменённые места.
    """
    changed = {key: pair for key, pair in submitted.items() if pair[0].state != pair[1].state}
    if not changed:
        return []
    errors: dict[str, str] = {}
    cleaned: dict[tuple[int, int], Place] = {}
    for (level_id, week), (draft, _orig) in changed.items():
        place, problems = clean(draft)
        errors.update({f"{field}:{level_id}:{week}": message for field, message in problems.items()})
        if place is not None:
            cleaned[level_id, week] = place
    if errors:
        raise ValidationFailed(errors)

    # Блокируем уровни, а не места: у нового уровня строк ещё нет. NO KEY UPDATE не мешает выдаче заданий.
    level_ids = sorted({level_id for level_id, _week in changed})
    found = (await session.scalars(
        select(Level.id).where(Level.id.in_(level_ids), Level.direction_code == direction)
        .order_by(Level.id).with_for_update(key_share=True))).all()
    if len(found) != len(level_ids):
        raise ValidationFailed({"places": "Обнови страницу: список уровней устарел."})
    rows = await load_places(session, level_ids)

    stale: dict[tuple[int, int], Place] = {}
    saved: list[tuple[int, int]] = []
    for key, place in sorted(cleaned.items()):
        row = rows.get(key)
        current = place_of(row)
        state = saved_draft(current).state
        if state == saved_draft(place).state:
            continue  # в другом окне записали то же самое
        if state != changed[key][1].state:
            stale[key] = current
            continue
        if row is None:
            row = LevelChallenge(level_id=key[0], week=key[1])
            session.add(row)
        row.text, row.points = place.text, place.points
        saved.append(key)
    if stale:
        raise PlacesConflict(stale)
    await session.flush()
    return saved
