"""Карточки контента «Зачем / Как / Глубже» (этап 04) и список недостающих материалов.

Карточки привязаны к назначению и программным дням: why — первый день задания (d1), how — d1+2, deep — d1+6.
Карточка ставится в bot_outbox, когда чек-лист этого программного дня уже доставлен. Ключ отправки отдельный для
каждой карточки (`content_deliveries`, UNIQUE(assignment_id, role)), поэтому повторные тики ничего не удваивают.
Сервис не вызывает Telegram и не коммитит. Тексты — bot_texts `content.*`; данные — снимок уровня назначения
и `content_items` уровня.
"""

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import (
    Assignment,
    Checklist,
    ChecklistLine,
    ContentDelivery,
    ContentItem,
    Direction,
    Level,
    UserProfile,
)
from natrium.services.content_links import approved_post, post_ref, validate_url
from natrium.services.events import record_event
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.texts import load_texts, render

ROLES = ("why", "how", "deep")
CARD_OFFSETS = {"why": 0, "how": 2, "deep": 6}  # от первого программного дня задания (d1)
CARD_DAYS = {"why": 1, "how": 3, "deep": 7}  # номер дня задания (для журнала)
TEXT_KEYS = [
    "content.why", "content.how", "content.deep", "content.preparing", "content.empty", "content.deep_preparing",
    "content.task",
    "content.prep", "content.plan_b", "content.copy_note", "content.podcast_about", "content.from_time",
]


@dataclass
class CardMessage:
    ref_key: str
    kind: str
    body: str
    media: str | None = None
    payload: dict | None = None


@dataclass
class QueuedCard:
    assignment_id: int
    role: str
    outbox_ids: list[int] = field(default_factory=list)


def _link(title: str, url: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>'


def timecode(url: str | None) -> str | None:
    """«mm:ss» из параметра ?t= (секунды). Таймкоды есть только у выпуска 37."""
    if not (url := _web_url(url)):
        return None
    values = parse_qs(urlsplit(url).query, keep_blank_values=True).get("t", [])
    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,9}", values[0]):
        return None
    seconds = int(values[0])
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _web_url(url: str | None, source_type: str | None = None) -> str | None:
    try:
        return validate_url(url, source_type=source_type)
    except ValueError:
        return None


def item_url(item: ContentItem) -> str | None:
    return _web_url(item.url, item.source_type)


def item_ready(item: ContentItem) -> bool:
    return item.status == "ready" and bool((item.body or "").strip() or item_url(item))


def _podcast_about(title: str) -> tuple[str, str | None]:
    head, sep, about = title.partition(": ")
    return (head, about) if sep else (title, None)


async def _items(session: AsyncSession, level_id: int, role: str) -> list[ContentItem]:
    return list((await session.scalars(
        select(ContentItem).where(ContentItem.level_id == level_id, ContentItem.role == role)
        .order_by(ContentItem.position, ContentItem.id)
    )).all())


def podcast_line(t: dict[str, str], item: ContentItem) -> str:
    """Выпуск подкаста: ссылка, таймкод («с mm:ss», если есть ?t=) и строка «о чём»."""
    title, about = _podcast_about(item.title)
    url = item_url(item)
    line = f"• {_link(title, url)}" if url else f"• {html.escape(title)}"
    if (stamp := timecode(url)):
        line += " · " + render(t["content.from_time"], time=stamp)
    if about:
        line += "\n  " + render(t["content.podcast_about"], about=about)
    if item.body and item.body.strip():
        line += "\n" + html.escape(item.body)
    return line


def _item_line(t: dict[str, str], item: ContentItem) -> str:
    """Готовый материал — текст или ссылка, остальные — «⏳ ещё не готов»."""
    if not item_ready(item):
        return render(t["content.preparing"], title=item.title)
    if item.source_type == "podcast":
        return podcast_line(t, item)
    url = item_url(item)
    title = _link(item.title, url) if url else f"<b>{html.escape(item.title)}</b>"
    body = "\n" + html.escape(item.body) if item.body and item.body.strip() else ""
    return f"• {title}{body}"


item_line = _item_line  # общий вид материала для «Библиотеки»
link = _link


async def render_card(
    session: AsyncSession, a: Assignment, role: str, *, copy_enabled: bool, channel: str
) -> list[CardMessage]:
    """Сообщения карточки: основное (всегда первое) и, для «Глубже» с включённым копированием, копии постов."""
    t = await load_texts(session, TEXT_KEYS)
    snap = a.level_snapshot
    direction = await session.get(Direction, a.direction_code)
    assert direction is not None
    head = dict(emoji=direction.emoji, title=snap["title"])
    items = await _items(session, a.level_id, role)
    ref = f"content:{a.id}:{role}"

    if role == "why":
        lines = [_item_line(t, i) for i in items]
        materials = "\n\n" + "\n".join(lines) if lines else ""
        why = snap.get("why_text") or (t["content.empty"] if not lines else "")
        body = render(t["content.why"], why=why, raw={"materials": materials}, **head)
        return [CardMessage(ref, "content", body)]

    if role == "how":
        lines = [_item_line(t, i) for i in items]
        practice = [
            render(t[key], **{name: snap[field_]})
            for key, name, field_ in (("content.task", "task", "task_text"), ("content.prep", "step", "prep_step_text"),
                                      ("content.plan_b", "plan_b", "plan_b_text"))
            if snap.get(field_)
        ]
        if not lines and not practice:
            lines = [t["content.empty"]]
        body = render(
            t["content.how"], raw={"materials": "\n\n" + "\n".join(lines) if lines else "",
                                   "practice": "\n\n" + "\n".join(practice) if practice else ""}, **head)
        return [CardMessage(ref, "content", body)]

    # deep: посты канала и подкасты
    lines: list[str] = []
    copies: list[CardMessage] = []
    for item in items:
        post = post_ref(item.url) if item.source_type == "telegram_post" else None
        if item_ready(item) and post is not None and approved_post(
            f"@{post[0]}", copy_enabled=copy_enabled, channel=channel,
        ):
            copies.append(CardMessage(
                f"{ref}:post:{item.id}", "content_post", f"📎 {_item_line(t, item).removeprefix('• ')}", media="copy",
                payload={"chat": f"@{post[0]}", "message_id": post[1], "title": item.title, "body": item.body},
            ))
        else:
            lines.append(_item_line(t, item))
    if copies:
        lines.append(t["content.copy_note"])
    if not any(item_ready(item) for item in items):
        lines.insert(0, t["content.deep_preparing"])
    body = render(t["content.deep"], raw={"materials": "\n".join(lines)}, **head)
    return [CardMessage(ref, "content", body), *copies]


async def _due(session: AsyncSession, a: Assignment, role: str, d1: int) -> tuple[int, bool]:
    """(program_day_index карточки, чек-лист этого дня уже доставлен)."""
    index = d1 + CARD_OFFSETS[role]
    state = await session.scalar(
        select(Checklist.delivery_state).where(Checklist.user_id == a.user_id, Checklist.program_day_index == index)
    )
    return index, state == "sent"


async def queue_user_content(
    session: AsyncSession, user_id: int, now: datetime, settings: Settings
) -> list[QueuedCard]:
    """Ставит в outbox карточки, срок которых пришёл (идемпотентно). Возвращает поставленное."""
    assignments = list((await session.scalars(
        select(Assignment).join(Direction, Direction.code == Assignment.direction_code)
        .where(Assignment.user_id == user_id, Assignment.status == "active",
               Assignment.return_of_assignment_id.is_(None))
        .order_by(Direction.position, Assignment.id)
    )).all())
    if not assignments:
        return []
    tz = (await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))) or settings.default_timezone
    not_before = morning_not_before(now, tz)
    done_roles: dict[int, set[str]] = {}
    for assignment_id, role in (await session.execute(
        select(ContentDelivery.assignment_id, ContentDelivery.role).where(ContentDelivery.user_id == user_id)
    )).all():
        done_roles.setdefault(assignment_id, set()).add(role)
    latest_sent = await session.scalar(
        select(func.max(Checklist.program_day_index))
        .where(Checklist.user_id == user_id, Checklist.delivery_state == "sent")
    ) or 0
    queued: list[QueuedCard] = []
    for a in assignments:
        if len(done_roles.get(a.id, ())) == len(ROLES):
            continue  # все три карточки уже поставлены
        d1 = await session.scalar(
            select(func.min(Checklist.program_day_index))
            .join(ChecklistLine, ChecklistLine.checklist_id == Checklist.id)
            .where(Checklist.user_id == user_id, ChecklistLine.assignment_id == a.id)
        )
        if d1 is None:
            continue
        for role in ROLES:
            if role in done_roles.get(a.id, ()):
                continue
            index, delivered = await _due(session, a, role, d1)
            stale = index < latest_sent  # догонялка (после деплоя или простоя): старые карточки не лавиной, а пропуском
            if not delivered and not stale:
                continue
            delivery_id = await session.scalar(
                insert(ContentDelivery)
                .values(user_id=user_id, assignment_id=a.id, role=role, day=CARD_DAYS[role], program_day_index=index,
                        state="skipped" if stale else "queued")
                .on_conflict_do_nothing(index_elements=[ContentDelivery.assignment_id, ContentDelivery.role])
                .returning(ContentDelivery.id)
            )
            if delivery_id is None or stale:
                continue
            card = QueuedCard(a.id, role)
            for message in await render_card(session, a, role, copy_enabled=settings.channel_copy_enabled,
                                             channel=settings.content_channel):
                outbox_id = await enqueue_message(
                    session, user_id=user_id, kind=message.kind, ref_key=message.ref_key, body=message.body,
                    not_before=not_before, media=message.media, payload=message.payload,
                )
                if outbox_id is not None:
                    card.outbox_ids.append(outbox_id)
            delivery = await session.get(ContentDelivery, delivery_id)
            assert delivery is not None
            delivery.outbox_id = card.outbox_ids[0] if card.outbox_ids else None
            await record_event(
                session, user_id=user_id, kind="content_queued", event_key=f"content_queued:{a.id}:{role}",
                occurred_at=now, assignment_id=a.id,
                payload={"role": role, "day": CARD_DAYS[role], "program_day_index": index},
            )
            queued.append(card)
    await session.flush()
    return queued


async def content_gaps(session: AsyncSession) -> list[tuple[str, str, str, str]]:
    """Недостающие материалы и некорректные ссылки: (где, роль, тип, название)."""
    rows = (await session.execute(
        select(Level.position, Level.title, ContentItem)
        .select_from(ContentItem)
        .join(Level, Level.id == ContentItem.level_id, isouter=True)
        .join(Direction, Direction.code == Level.direction_code, isouter=True)
        .order_by(Direction.position.nulls_last(), Level.position.nulls_last(), ContentItem.position, ContentItem.id)
    )).all()
    result = []
    for lpos, ltitle, item in rows:
        if item_ready(item) and (not item.url or item_url(item)):
            continue
        where = f"{item.topic} · уровень {lpos}: {ltitle}" if item.level_id is not None else f"библиотека · {item.topic}"
        result.append((where, item.role, item.source_type, item.title))
    return result
