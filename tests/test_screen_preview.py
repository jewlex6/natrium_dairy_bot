"""Экраны предпросмотра на ученике-образце: настоящий habit_screen в транзакции, которая откатывается."""

import asyncio

import pytest
from sqlalchemy import func, select, update

from natrium.db import Base
from natrium.models import BotText, Level
from natrium.services import screen_preview
from natrium.services.screen_preview import NEW_STEPS, PreviewView, preview_screens

PAGES = ("home", "tasks", "settings", "stats", "path", "achievements", "library", "diary")
SYMBOLS = {"@task": "tasks", "@setup": "tasks", "@path": "path", "@topic": "library", "@month": "stats"}
VIEWS = [PreviewView(page, page) for page in PAGES] + [
    PreviewView(symbol, page, symbol) for symbol, page in SYMBOLS.items()
]
NEW_VIEWS = [PreviewView(f"new:{step}", "onboarding", student=f"new:{step}") for step in NEW_STEPS]


async def counts(session_factory) -> dict[str, int]:
    async with session_factory() as s:
        return {t.name: await s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}


def kinds(screen) -> set[str]:
    return {card.view.type for card in screen.cards if card.view}


async def render(engine, clock, views=VIEWS, **options):
    return await preview_screens(engine, now=clock.now(), views=views, **options)


async def test_every_screen_is_built_and_nothing_is_saved(world, engine, clock, session_factory):
    before = await counts(session_factory)
    screens = await render(engine, clock)

    assert set(screens) == {view.id for view in VIEWS}
    assert not [key for key, screen in screens.items() if screen.title == "Экран недоступен"]
    home = screens["home"]
    assert home.subtitle.startswith("Неделя 3 · Этап 1")
    assert home.hero.streak == 8 and {day.state for day in home.hero.days} & {"done", "today"}
    assert {"checklist", "challenges", "next_checklist", "sections"} <= kinds(home)
    rows = next(card.view for card in home.cards if card.view and card.view.type == "checklist").rows
    assert [row.state for row in rows].count("done") == 1 and "wait" in {row.state for row in rows}
    tasks = [card.view for card in screens["tasks"].cards if card.view and card.view.type == "task"]
    assert any(view.is_new for view in tasks) and any(view.week_done for view in tasks)
    assert "task_what" in kinds(screens["@task"])
    assert screens["@setup"].title == "Настройка задания"
    assert "ladder" in kinds(screens["@path"])
    assert {"done", "pending"} <= {
        level.state for card in screens["@path"].cards if card.view and card.view.type == "ladder"
        for level in card.view.levels
    }
    assert len(kinds(screens["diary"]) & {"diary_day", "diary_entry"}) == 2
    freeze = next(card.view for card in screens["stats"].cards if card.view and card.view.type == "points").freeze
    assert freeze.buy is not None
    assert screens["achievements"].progress.current == 2
    shelves = [card.view for card in screens["library"].cards if card.view and card.view.type == "topic"]
    assert any(view.studied for view in shelves)
    assert "material" in kinds(screens["@topic"])
    assert screens["@month"].cards[0].calendar is not None
    assert await counts(session_factory) == before


async def test_first_run_steps(world, engine, clock, session_factory):
    before = await counts(session_factory)
    screens = await render(engine, clock, NEW_VIEWS)

    assert {screen.page for screen in screens.values()} == {"onboarding"}
    assert not [key for key, screen in screens.items() if screen.title == "Экран недоступен"]
    for step, view in (("timezone", "timezone"), ("mode", "mode"), ("time", "time"), ("goal_long", "goal"),
                       ("goal_short", "goal"), ("tasks", "setup"), ("prep", "coupons"), ("done", "finish")):
        assert view in kinds(screens[f"new:{step}"]), step
    assert await counts(session_factory) == before


async def test_prepare_is_visible_even_after_its_own_commit(world, engine, clock, session_factory):
    async with session_factory() as s:
        original = await s.scalar(select(BotText.body).where(BotText.key == "stats.legend"))
    before = await counts(session_factory)

    async def prepare(session):
        await session.execute(update(BotText).where(BotText.key == "stats.legend").values(body="Черновая легенда"))
        session.add(BotText(key="app.test.label", body="x", description="x"))
        await session.commit()

    views = [PreviewView("month", "stats", "@month"), PreviewView("new", "onboarding", student="new:mode")]
    screens = await render(engine, clock, views, prepare=prepare)

    assert screens["month"].cards[1].text == "Черновая легенда"
    async with session_factory() as s:
        assert await s.scalar(select(BotText.body).where(BotText.key == "stats.legend")) == original
    assert await counts(session_factory) == before


async def test_failure_rolls_everything_back(world, engine, clock, session_factory, monkeypatch):
    before = await counts(session_factory)

    async def broken(ctx):
        await ctx.session.commit()
        raise RuntimeError("сбой экрана")

    monkeypatch.setattr(screen_preview, "habit_screen", broken)
    with pytest.raises(RuntimeError, match="сбой экрана"):
        await render(engine, clock)
    assert await counts(session_factory) == before


async def test_unknown_student_or_symbol(world, engine, clock):
    with pytest.raises(ValueError):
        await render(engine, clock, [PreviewView("x", "home", student="new:unknown")])
    with pytest.raises(ValueError):
        await render(engine, clock, [PreviewView("x", "home", "@unknown")])


async def test_parallel_calls_do_not_wait_for_each_other(world, engine, clock, session_factory):
    before = await counts(session_factory)
    inside = []
    both = asyncio.Event()

    async def prepare(session):
        inside.append(session)

    original = screen_preview._render

    async def meet(session, *args):
        # Оба вызова уже создали образцы и не откатились: ни один не ждёт замков другого.
        inside.remove(session) if session in inside else None
        if not inside:
            both.set()
        await asyncio.wait_for(both.wait(), 5)
        return await original(session, *args)

    screen_preview._render = meet
    try:
        first, second = await asyncio.wait_for(asyncio.gather(
            render(engine, clock, VIEWS[:1], prepare=prepare), render(engine, clock, VIEWS[:1], prepare=prepare),
        ), 10)
    finally:
        screen_preview._render = original
    assert first["home"].subtitle == second["home"].subtitle
    assert await counts(session_factory) == before


@pytest.mark.parametrize("missing", [
    Level.direction_code == "sleep",
    Level.key == "nutrition.food_diary",
    Level.position > 1,
    Level.id > 0,
])
async def test_incomplete_catalog(world, engine, clock, session_factory, missing):
    async with session_factory() as s:
        await s.execute(update(Level).where(missing).values(is_active=False))
        await s.commit()
    before = await counts(session_factory)

    screens = await render(engine, clock, VIEWS + NEW_VIEWS)

    assert len(screens) == len(VIEWS) + len(NEW_VIEWS)
    assert await counts(session_factory) == before
