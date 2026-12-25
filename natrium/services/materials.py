"""Материалы по полкам: где ученик встречает материал, в каком порядке и как это выглядит.

Полка — это `level-<id>` (материалы уровня), тема библиотеки (`sleep` и т. п.) или `hidden` (вне библиотеки).
`todo` — не полка, а очередь пустых материалов со всех полок программы. Изменяющие функции не коммитят — коммит
на вызывающем, как в `catalog_admin`; предпросмотр проводит черновик теми же функциями и всё откатывает.
"""

import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from natrium.models import Assignment, ContentItem, Direction, Level
from natrium.models.catalog import DIRECTIONS
from natrium.services import content, habit_screens, level_editor, library
from natrium.services.app_texts import load_labels
from natrium.services.assignments import level_snapshot
from natrium.services.catalog_admin import (
    LEVEL_CONTENT_ROLES,
    LIBRARY_CONTENT_ROLES,
    CatalogNotFound,
    EditConflict,
    EditResult,
    ValidationFailed,
    create_content,
    delete_content,
    update_content,
)
from natrium.services.level_variants import MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.screen_preview import PreviewView, preview_screens

TODO, HIDDEN = "todo", "hidden"
TOPIC_TITLE = {"nutrition": "Питание", "sleep": "Сон", "activity": "Активность", "habits": "Привычки"}
TOPIC_EMOJI = {"habits": "✅"}
MATERIAL_FIELDS = ("title", "body", "url", "status", "role", "source_type")
NOT_HERE = "Материала нет на этой полке: обнови страницу."
NEW_TITLE = "Новый материал"  # в предпросмотре, пока название не введено


@dataclass(frozen=True)
class Shelf:
    id: str
    topic: str | None = None
    level: Level | None = None

    @property
    def accepts_new(self) -> bool:
        return self.id in library.TOPICS or (self.level is not None and self.level.is_active)


def level_shelf_id(level_id: int) -> str:
    return f"level-{level_id}"


def shelf_id_of(item: ContentItem) -> str:
    if item.level_id is not None:
        return level_shelf_id(item.level_id)
    return item.topic if item.topic in library.TOPICS and item.role in LIBRARY_CONTENT_ROLES else HIDDEN


def is_watch(item: ContentItem) -> bool:
    return library.item_kind(item) in ("video", "podcast")


def is_empty(item: ContentItem) -> bool:
    """Ни текста, ни ссылки: ученик видит только название."""
    return not ((item.body or "").strip() or content.item_url(item))


def _ordered(shelf_id: str, items: list[ContentItem]) -> list[ContentItem]:
    """Порядок ученика: у уровня сначала «Посмотреть», затем «Почитать глубже»."""
    by_level = shelf_id.startswith("level-")
    return sorted(items, key=lambda item: (by_level and not is_watch(item), item.position, item.id))


async def get_shelf(session: AsyncSession, shelf_id: str) -> Shelf:
    if shelf_id in library.TOPICS:
        return Shelf(shelf_id, topic=shelf_id)
    if shelf_id in (TODO, HIDDEN):
        return Shelf(shelf_id)
    prefix, _, number = shelf_id.partition("-")
    if prefix == "level" and number.isascii() and number.isdigit() and len(number) < 10:
        level = await session.get(Level, int(number))
        if level is not None:
            return Shelf(level_shelf_id(level.id), topic=level.direction_code, level=level)
    raise CatalogNotFound("Такой полки нет.")


# ---------------------------------------------------------------- все полки разом

@dataclass
class Topic:
    code: str
    title: str
    emoji: str
    shelves: list[Shelf]


@dataclass
class Board:
    topics: list[Topic]
    items: dict[str, list[ContentItem]]  # полка → материалы в порядке ученика
    shelves: dict[str, Shelf] = field(default_factory=dict)

    def of(self, shelf_id: str) -> list[ContentItem]:
        return self.items.get(shelf_id, [])

    def empty_count(self, shelf_id: str) -> int:
        return sum(map(is_empty, self.of(shelf_id)))

    def program_shelves(self) -> list[Shelf]:
        """Полки, которые видит ученик, в порядке списка слева."""
        return [shelf for topic in self.topics for shelf in topic.shelves
                if shelf.level is None or shelf.level.is_active]

    def todo(self) -> list[tuple[Shelf, ContentItem]]:
        return [(shelf, item) for shelf in self.program_shelves() for item in self.of(shelf.id) if is_empty(item)]


async def load_board(session: AsyncSession) -> Board:
    directions = (await session.scalars(
        select(Direction).where(Direction.code.in_(DIRECTIONS)).order_by(Direction.position))).all()
    levels = (await session.scalars(
        select(Level).order_by(Level.is_active.desc(), Level.position, Level.id)
        .execution_options(populate_existing=True))).all()
    rows = await session.scalars(select(ContentItem).execution_options(populate_existing=True))
    items: dict[str, list[ContentItem]] = {}
    for item in rows:
        items.setdefault(shelf_id_of(item), []).append(item)
    items = {shelf_id: _ordered(shelf_id, found) for shelf_id, found in items.items()}

    emoji = {d.code: d.emoji for d in directions} | TOPIC_EMOJI
    order = [d.code for d in directions] + [code for code in library.TOPICS if code not in DIRECTIONS]
    topics = []
    for code in order:
        shelves = [Shelf(code, topic=code)]
        # Уровень вне программы нужен, только пока на нём лежат материалы.
        shelves += [Shelf(level_shelf_id(lv.id), topic=code, level=lv) for lv in levels
                    if lv.direction_code == code and (lv.is_active or level_shelf_id(lv.id) in items)]
        topics.append(Topic(code, TOPIC_TITLE[code], emoji.get(code, ""), shelves))
    board = Board(topics, items)
    board.shelves = {shelf.id: shelf for topic in topics for shelf in topic.shelves}
    board.shelves |= {HIDDEN: Shelf(HIDDEN), TODO: Shelf(TODO)}
    return board


def _plain(value: str) -> str:
    return value.casefold().replace("ё", "е")


def search(board: Board, query: str) -> list[tuple[Shelf, ContentItem]]:
    needle = _plain(query)
    shelves = [shelf for topic in board.topics for shelf in topic.shelves] + [board.shelves[HIDDEN]]
    return [
        (shelf, item) for shelf in shelves for item in board.of(shelf.id)
        if any(needle in _plain(part or "") for part in (item.title, item.body, item.url))
    ]


# ---------------------------------------------------------------- операции

async def _rows(session: AsyncSession, shelf: Shelf, *, lock: bool = False) -> list[ContentItem]:
    stmt = select(ContentItem)
    if shelf.level is not None:
        stmt = stmt.where(ContentItem.level_id == shelf.level.id)
    else:
        stmt = stmt.where(ContentItem.level_id.is_(None))
        if shelf.topic:
            stmt = stmt.where(ContentItem.topic == shelf.topic)
    if lock:
        stmt = stmt.with_for_update()
    rows = await session.scalars(stmt.execution_options(populate_existing=True))
    return _ordered(shelf.id, [item for item in rows if shelf_id_of(item) == shelf.id])


async def shelf_items(session: AsyncSession, shelf: Shelf) -> list[ContentItem]:
    return await _rows(session, shelf)


async def _owned(session: AsyncSession, shelf: Shelf, item_id: int) -> ContentItem:
    item = await session.scalar(
        select(ContentItem).where(ContentItem.id == item_id).with_for_update()
        .execution_options(populate_existing=True))
    if item is None or shelf_id_of(item) != shelf.id:
        raise CatalogNotFound(NOT_HERE)
    return item


def _placement(shelf: Shelf, role: str) -> dict[str, str]:
    """Уровень, тема и роль по полке: роль приводится к допустимой для неё."""
    if shelf.level is not None:
        return {"level_id": str(shelf.level.id), "topic": shelf.topic, "role": role}
    return {"level_id": "", "topic": shelf.topic, "role": role if role in LIBRARY_CONTENT_ROLES else "library"}


def _content_values(values: dict[str, str]) -> dict[str, str]:
    return {key: values[key] for key in MATERIAL_FIELDS if key in values and key != "role"}


async def create_material(
    session: AsyncSession, shelf: Shelf, values: dict[str, str], request_key: str,
) -> EditResult:
    if shelf.topic is None:
        raise CatalogNotFound("На эту полку материалы не добавляются.")
    role = values.get("role", "") if shelf.level is not None else "library"
    return await create_content(session, _content_values(values) | _placement(shelf, role), request_key)


async def update_material(
    session: AsyncSession, shelf: Shelf, item_id: int, values: dict[str, str], stamp: str,
    target: Shelf | None = None,
) -> EditResult:
    """`target` — другая полка: материал переезжает в её конец."""
    item = await _owned(session, shelf, item_id)
    data = _content_values(values)
    if target is not None and target.id != shelf.id:
        if target.topic is None:
            raise ValidationFailed({"level_id": "Где лежит: выбери тему или уровень"})
        data |= _placement(target, values.get("role") or item.role)
        data["position"] = str(min(max((row.position for row in await _rows(session, target)), default=0) + 1, 999))
    elif shelf.level is not None:
        data |= _placement(shelf, values.get("role") or item.role)
    elif item.role in LIBRARY_CONTENT_ROLES:
        # Без переноса тема и роль остаются: сохранение не должно само открыть ученику скрытый материал.
        data |= {"level_id": "", "topic": item.topic, "role": item.role}
    else:
        raise ValidationFailed({"level_id": "Где лежит: выбери тему или уровень"})
    return await update_content(session, item_id, data, stamp)


async def delete_material(session: AsyncSession, shelf: Shelf, item_id: int, stamp: str) -> EditResult:
    await _owned(session, shelf, item_id)
    return await delete_content(session, item_id, stamp, confirmed=True)


async def move_material(
    session: AsyncSession, shelf: Shelf, item_id: int, step: int, stamp: str,
) -> tuple[EditResult, list[int]]:
    """Меняет материал местами с соседом (у уровня — внутри группы). Возвращает результат и id изменённых."""
    items = await _rows(session, shelf, lock=True)
    item = next((row for row in items if row.id == item_id), None)
    if item is None:
        raise CatalogNotFound(NOT_HERE)
    if item.updated_at.isoformat() != stamp:
        raise EditConflict()
    group = items if shelf.level is None else [row for row in items if is_watch(row) == is_watch(item)]
    index = group.index(item) + step
    if not 0 <= index < len(group):
        return EditResult(item, False), []
    before = {row.id: row.position for row in items}
    # Одинаковые позиции менять местами нечем: сначала нумеруем всю полку в текущем порядке.
    positions = {row.id: number for number, row in enumerate(items, 1)}
    other = group[index]
    positions[item.id], positions[other.id] = positions[other.id], positions[item.id]
    for row in items:
        row.position = positions[row.id]
    await session.flush()
    return EditResult(item, True), [row.id for row in items if before[row.id] != row.position]


# ---------------------------------------------------------------- предпросмотр

@dataclass(frozen=True)
class Draft:
    item_id: int | None  # None — ещё не добавленный
    shelf_id: str
    target_id: str
    values: dict[str, str]


async def _apply(session: AsyncSession, draft: Draft) -> int | None:
    """Проводит черновик тем же путём, что и сохранение. Возвращает id записи."""
    shelf = await get_shelf(session, draft.shelf_id)
    values = dict(draft.values)
    if draft.item_id is None:
        values["title"] = values.get("title", "").strip() or NEW_TITLE
        return (await create_material(session, shelf, values, secrets.token_hex(16))).obj.id
    item = await session.get(ContentItem, draft.item_id)
    if item is None:
        return None
    target = await get_shelf(session, draft.target_id)
    await update_material(session, shelf, item.id, values, item.updated_at, target)
    return item.id


async def _show_level(topic: str, level_id: int, ctx, view: PreviewView) -> None:
    """Библиотека образца на этом уровне: если образец его не проходил, добавляем пройденный."""
    assignment = await ctx.session.scalar(
        select(Assignment).where(
            Assignment.user_id == ctx.user_id, Assignment.level_id == level_id,
            Assignment.status.in_(library.LEVEL_CARD_STATUSES))
        .order_by(Assignment.id.desc()).limit(1))
    if assignment is None:
        snap = level_snapshot(await ctx.session.get(Level, level_id))
        if options := snap.pop(VARIANT_OPTIONS, None):
            snap = {**options[MAIN_VARIANT], "variant_key": MAIN_VARIANT}
        assignment = Assignment(
            user_id=ctx.user_id, direction_code=topic, level_id=level_id, level_snapshot=snap, status="closed",
            already_doing=False, plan_b=False, accelerated=False, starts_program_week=1, setup_step="done",
            target_per_week=snap["target_per_week"], closed_at=ctx.now, close_reason="replaced",
        )
        ctx.session.add(assignment)
        await ctx.session.flush()
    ctx.target = f"{topic}:lv:{assignment.id}"


async def preview(
    engine: AsyncEngine, *, shelf_id: str, active: int | str | None, drafts: Sequence[Draft], now: datetime,
    copy_enabled: bool, channel: str,
) -> dict:
    """Экраны и сообщение чата для открытого материала с несохранёнными правками; в базе ничего не остаётся."""
    result: dict = {"shelf": shelf_id, "screens": {}, "chat": [], "day": None, "needle": ""}
    state: dict = {}

    async def prepare(session: AsyncSession) -> None:
        shelf = state["shelf"] = await get_shelf(session, shelf_id)
        active_id = active
        for draft in drafts:
            item_id = await _apply(session, draft)
            if draft.item_id is None and active == "new":
                active_id = item_id
        await session.flush()
        item = None
        if isinstance(active_id, int):
            item = await session.get(ContentItem, active_id, populate_existing=True)
        if item is not None and shelf_id_of(item) != shelf.id:
            item = None
        t = await load_labels(session)
        if item is not None:
            result["needle"] = habit_screens.material_source(item, t)[0]
        if shelf.level is None:
            if item is not None and shelf.topic:
                state["target"] = f"{shelf.topic}:{await library.item_page_of(session, item)}"
            return
        role = item.role if item is not None else next(
            (row.role for row in await _rows(session, shelf) if row.role in LEVEL_CONTENT_ROLES), "why")
        built = await level_editor.build_preview(session, shelf.level, level_editor.STATE_MAIN, now=now)
        result["screens"]["task"] = built["screens"]["task"]
        assignment = level_editor.draft_assignment(shelf.level, level_editor.STATE_MAIN)
        result["chat"] = [message.body for message in await content.render_card(
            session, assignment, role, copy_enabled=copy_enabled, channel=channel)]
        result["day"] = content.CARD_DAYS[role]

    async def arrange(ctx, view: PreviewView) -> None:
        shelf = state["shelf"]
        if shelf.level is not None:
            await _show_level(shelf.topic, shelf.level.id, ctx, view)
        else:
            ctx.target = state.get("target", f"{shelf.topic}:0")

    views = [] if shelf_id == HIDDEN else [PreviewView("library", "library")]
    screens = await preview_screens(engine, now=now, prepare=prepare, arrange=arrange, views=views)
    result["screens"] |= {
        name: screen.model_dump(mode="json", by_alias=True, exclude_none=True) for name, screen in screens.items()
    }
    return result
