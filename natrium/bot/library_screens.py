"""Экраны «Библиотеки» (этап 04, фаза B): темы, список материалов с пагинацией, материал."""

import html

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.menu_screens import button, clip
from natrium.models import ContentItem, Direction
from natrium.services.content import item_ready, item_url, link, podcast_line
from natrium.services.library import ICONS, TOPICS, items_page, item_page_of, level_cards
from natrium.services.texts import load_texts, render

KEYS = [
    "menu.title.library", "menu.btn.back", "lib.intro", *(f"lib.topic.{t}" for t in TOPICS), "lib.topic_title",
    "lib.levels_head", "lib.items_head", "lib.empty", "lib.preparing_mark", "lib.item_preparing", "lib.item_link",
    "content.preparing", "content.from_time", "content.podcast_about",
]
BUTTON_LIMIT = 60


def short(title: str) -> str:
    return title if len(title) <= BUTTON_LIMIT else title[:BUTTON_LIMIT - 1].rstrip() + "…"


async def build_library_home(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, KEYS)
    body = f"<b>{t['menu.title.library']}</b>\n\n{t['lib.intro']}"
    rows = [[button(t[f"lib.topic.{topic}"], f"lib:t:{topic}:0")] for topic in TOPICS]
    return body, InlineKeyboardMarkup(inline_keyboard=rows)


async def build_topic(
    session: AsyncSession, user_id: int, topic: str, page: int
) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, KEYS)
    cards = await level_cards(session, user_id, topic)
    listing = await items_page(session, topic, page)
    emoji = {d.code: d.emoji for d in (await session.scalars(select(Direction))).all()}
    blocks = [render(t["lib.topic_title"], topic=t[f"lib.topic.{topic}"], page=listing.page + 1, pages=listing.pages)]
    rows = []
    if cards:
        blocks.append(t["lib.levels_head"])
        for a in cards:
            rows.append([button(short(f"{emoji.get(a.direction_code, '')} {a.level_snapshot['title']}".strip()),
                                f"lib:l:{a.id}")])
    if listing.items:
        blocks.append(render(t["lib.items_head"], page=listing.page + 1, pages=listing.pages))
        for item in listing.items:
            mark = "" if item_ready(item) else t["lib.preparing_mark"]
            rows.append([button(short(f"{mark}{ICONS.get(item.source_type, '📄')} {item.title}"), f"lib:i:{item.id}")])
        nav = []
        if listing.page > 0:
            nav.append(button("◀️", f"lib:t:{topic}:{listing.page - 1}"))
        if listing.page < listing.pages - 1:
            nav.append(button("▶️", f"lib:t:{topic}:{listing.page + 1}"))
        if nav:
            rows.append(nav)
    elif not cards:
        blocks.append(t["lib.empty"])
    rows.append([button(t["menu.btn.back"], "lib:home")])
    return clip("\n\n".join(blocks)), InlineKeyboardMarkup(inline_keyboard=rows)


async def build_item(session: AsyncSession, item: ContentItem) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, KEYS)
    if not item_ready(item):
        body = render(t["lib.item_preparing"], title=item.title)
    elif item.source_type == "podcast":
        body = "🎧 " + podcast_line(t, item).removeprefix("• ")
    else:
        parts = [f"<b>{html.escape(item.title)}</b>"]
        if item.body:
            parts.append(html.escape(item.body))
        if url := item_url(item):
            parts.append(render(t["lib.item_link"], raw={"link": link("Открыть", url)}))
        body = "\n\n".join(parts)
    page = await item_page_of(session, item)
    markup = InlineKeyboardMarkup(inline_keyboard=[[button(t["menu.btn.back"], f"lib:t:{item.topic}:{page}")]])
    return clip(body), markup
