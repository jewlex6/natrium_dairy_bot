"""Библиотека Mini App и видимость материалов каталога."""

import pytest
from aiogram.methods import CopyMessage, GetChat
from sqlalchemy import select

from natrium.models import Assignment, ContentItem, Level, UserProfile
from natrium.services.assignments import create_setup_assignment
from natrium.services.library import items_page
from tests.factories import add_assignment, assignments_of, create_user
from tests.factories import HABITS, actions, authorization, habit_client, open_page
from tests.test_hybrid_bot import app_pages


@pytest.mark.parametrize(("access_days", "expected"), [(None, "Доступ к программе пока не открыт"), (1, "Доступ закончился")])
async def test_library_shortcuts_show_access_status(world, access_days, expected):
    await create_user(world, access_days=access_days, levels={})
    world.clock.advance(days=2)
    await world.command("/library")
    await world.press("lib:t:nutrition:0")
    for message in world.sends()[-2:]:
        assert expected in message.text and "@natrium_test" in message.text
        [[button]] = message.reply_markup.inline_keyboard
        assert button.text == "Проверить доступ" and app_pages(message.reply_markup) == {"home"}


async def test_library_shortcuts_resume_onboarding(world):
    uid = await create_user(world, onboarded=False, levels={})
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.onboarding_step = "goal_short"
    await world.command("/library")
    await world.press("lib:home")
    assert [app_pages(message.reply_markup) for message in world.sends()[-2:]] == [
        {"onboarding"}, {"onboarding"},
    ]


async def add_items(world, topic: str, n: int, **kw) -> None:
    async with world.session_factory() as s:
        for i in range(n):
            s.add(ContentItem(key=f"test-{topic}-{kw.get('tag', 'x')}-{i}", topic=topic, role="library",
                              source_type=kw.get("source_type", "card"), title=kw.get("title", f"Тест {i:02d}"),
                              body=kw.get("body"), url=kw.get("url"), status=kw.get("status", "ready"), position=100 + i))
        await s.commit()


async def test_topics_and_pagination(world, tmp_path, monkeypatch):
    await create_user(world, levels={})
    await add_items(world, "habits", 14)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        home = await open_page(client, headers, "library")
        assert {action["target"] for action in actions(home)} == {
            "nutrition:0", "sleep:0", "activity:0", "habits:0",
        }
        async with world.session_factory() as session:
            for number in range(3):
                expected = await items_page(session, "habits", number)
                page = await open_page(client, headers, "library", f"habits:{number}")
                assert all(any(card.get("title", "").endswith(item.title) for card in page["cards"])
                           for item in expected.items)
                assert len(expected.items) == (8 if number < 2 else expected.total - 16)


async def test_closed_and_current_level_cards_are_private(world, tmp_path, monkeypatch):
    uid = await create_user(world, levels={"nutrition.vegetables": {}})
    await create_user(world, telegram_id=778, levels={})
    (previous,) = await assignments_of(world, uid, "active")
    async with world.session_factory.begin() as session:
        old = await session.get(Assignment, previous.id)
        old.status = "closed"
        await session.flush()
        current = await add_assignment(session, uid, "nutrition.meal_prep", now=world.clock.now())
        current_id = current.id

    async with habit_client(world, tmp_path, monkeypatch) as client:
        owner = authorization(777, world.clock.now())
        other = authorization(778, world.clock.now())
        page = await open_page(client, owner, "library", "nutrition:0")
        targets = {action.get("target") for action in actions(page)}
        assert {f"nutrition:lv:{previous.id}", f"nutrition:lv:{current_id}"} <= targets
        target = f"nutrition:level:{previous.id}"
        previous_card = await open_page(client, owner, "library", target)
        assert "2–3 порции овощей в день" in previous_card["title"]
        assert (await client.get(HABITS, headers=other, params={"page": "library", "target": target})).status_code == 404


async def test_only_ready_https_materials_offer_links(world, tmp_path, monkeypatch):
    await create_user(world, levels={})
    await add_items(world, "sleep", 1, source_type="video", title="Упражнение", url="javascript:alert(1)")
    await add_items(world, "sleep", 1, tag="preparing", title="Материал в работе", status="preparing")
    await add_items(world, "sleep", 1, tag="podcast", source_type="podcast",
                    title="Подкаст", url="https://youtu.be/4zRWPdjjGTQ?t=1587")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        async with world.session_factory() as session:
            last = await items_page(session, "sleep", 100)
        pages = [await open_page(client, headers, "library", f"sleep:{i}") for i in range(last.pages)]
        cards = [card for page in pages for card in page["cards"]]
        for name, message in (("Упражнение", "Видео ещё не готово"), ("Материал в работе", "Материал ещё не готов")):
            [item] = [card for card in cards if card.get("title", "").endswith(name)]
            assert item["text"] == message and "actions" not in item
            assert item["view"]["ready"] is False and "study" not in item["view"] and "url" not in item["view"]
        [podcast] = [card for card in cards if card.get("title", "") == "🎧 Подкаст"]
        assert podcast["actions"][0]["url"] == "https://youtu.be/4zRWPdjjGTQ?t=1587"


async def test_library_post_link_does_not_call_telegram(world, tmp_path, monkeypatch):
    await create_user(world, levels={})
    async with habit_client(world, tmp_path, monkeypatch) as client:
        library = await open_page(client, authorization(777, world.clock.now()), "library", "nutrition:0")
    assert any(action.get("url") == "https://t.me/natriumcf/3077" for action in actions(library))
    assert not world.rec.sent(CopyMessage) and not world.rec.sent(GetChat)


async def test_library_level_selection_and_kind_filter(world, tmp_path, monkeypatch):
    uid = await create_user(world, levels={"nutrition.vegetables": {}})
    (current,) = await assignments_of(world, uid, "active")
    async with world.session_factory() as session:
        for number, (role, source_type) in enumerate((("how", "video"), ("why", "card"), ("library", "podcast"))):
            session.add(ContentItem(
                key=f"test-level-{number}", topic="nutrition", role=role, source_type=source_type,
                level_id=current.level_id if role != "library" else None, title=f"Уровневый {number}",
                status="ready", body="текст", position=200 + number))
        await session.commit()

    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        base = f"nutrition:lv:{current.id}"
        page = await open_page(client, headers, "library", base)
        [row] = [c["view"] for c in page["cards"] if c.get("view", {}).get("type") == "levels_row"]
        assert [item["selected"] for item in row["items"]].count(True) == 1 and not row["general"]["selected"]
        titles = [c["view"]["title"] for c in page["cards"] if c.get("view", {}).get("type") == "material"]
        assert {"Уровневый 0", "Уровневый 1"} <= set(titles) and "Уровневый 2" not in titles
        card = await open_page(client, headers, "library", f"nutrition:level:{current.id}")
        in_card = [c["view"]["title"] for c in card["cards"] if c.get("view", {}).get("type") == "material"]
        assert sorted(in_card) == sorted(titles) and card["hero"]["type"] == "task"

        video = await open_page(client, headers, "library", f"{base}:video")
        shown = [c["view"] for c in video["cards"] if c.get("view", {}).get("type") == "material"]
        assert shown and all(item["kind"] == "video" for item in shown)
        [chips] = [c["view"]["items"] for c in video["cards"] if c.get("view", {}).get("type") == "filter"]
        assert all(chip["open"]["target"].startswith(base) for chip in chips)
        assert [chip["open"]["target"] for chip in chips if chip["selected"]] == [f"{base}:video"]
        empty = await open_page(client, headers, "library", f"{base}:template")
        assert empty["cards"][-1]["text"] == "К этому уровню пока нет материалов"


async def test_library_levels_are_complete_and_private(world, tmp_path, monkeypatch):
    uid = await create_user(world, levels={"nutrition.vegetables": {}})
    other = await create_user(world, telegram_id=778, levels={"nutrition.vegetables": {}})
    (mine,) = await assignments_of(world, uid, "active")
    (foreign,) = await assignments_of(world, other, "active")
    async with world.session_factory.begin() as session:
        (await session.get(Assignment, mine.id)).status = "closed"
        await session.flush()
        waiting = await create_setup_assignment(
            session, uid, await session.scalar(select(Level).where(Level.key == "nutrition.meal_prep")))
        waiting_id = waiting.id
    async with world.session_factory() as session:
        catalog = list(await session.scalars(select(Level.position).where(
            Level.direction_code == "nutrition", Level.is_active.is_(True)).order_by(Level.position)))

    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        page = await open_page(client, headers, "library", "nutrition:0")
        [card] = [c for c in page["cards"] if c.get("view", {}).get("type") == "levels_row"]
        items = card["view"]["items"]
        assert [item["level"] for item in items] == catalog
        assert [item["state"] for item in items] == ["done"] + ["locked"] * (len(catalog) - 1)
        assert all(("open" in item) == (item["state"] != "locked") for item in items)
        assert card["actions"] == [card["view"]["general"]["open"], *(i["open"] for i in items if "open" in i)]
        for target in (f"nutrition:lv:{foreign.id}", f"nutrition:lv:{waiting_id}", "nutrition:lv:999999",
                       f"sleep:lv:{mine.id}", f"habits:lv:{mine.id}", f"nutrition:lv:{mine.id}:unknown",
                       f"nutrition:level:{waiting_id}"):
            response = await client.get(HABITS, headers=headers, params={"page": "library", "target": target})
            assert response.status_code == 404, target
