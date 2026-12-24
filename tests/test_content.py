"""Карточки контента «Зачем / Как / Глубже» (этап 04, фаза A): расписание по программным дням, тексты, копирование
постов канала, недостающие материалы. Время — FixedClock и тики планировщика (утренний режим 8:30)."""

from datetime import time
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import CopyMessage, GetChat, GetChatMember
from sqlalchemy import func, select

from natrium.bot.outbox_sender import send_outbox_message
from natrium.models import Assignment, ContentDelivery, ContentItem, Level, TelegramUser
from natrium.services import content as content_service
from natrium.services.schedule import MORNING
from tests.factories import (
    complete_card, create_user, db_all, events_of, make_world, msk, outbox_of, slot_of,
)
from tests.telegram import net_error
from tests.test_progression import START, WALK, play, setup, week_start

VEG = {"nutrition.vegetables": {}}


def texts_sent(world) -> list[str]:
    return [m.text for m in world.sends()]


def cards(world, head: str) -> list[str]:
    return [t for t in texts_sent(world) if t.startswith(head)]


async def tick_with_legacy_content(world, at):
    await world.tick(at)
    async with world.session_factory.begin() as session:
        users = await session.scalars(select(TelegramUser.id))
        queued = []
        for user_id in users:
            queued.extend(await content_service.queue_user_content(session, user_id, world.clock.now(), world.settings))
    for card in queued:
        for outbox_id in card.outbox_ids:
            await send_outbox_message(world.bot, world.session_factory, world.clock, outbox_id, settings=world.settings)


async def run_days(world, first, count: int, *, repeats: int = 2) -> None:
    """Слоты чек-листов count дней подряд; каждый тик повторяется (повторы не должны ничего удваивать)."""
    from datetime import timedelta

    for i in range(count):
        at = slot_of(first + timedelta(days=i), MORNING, time(8, 30))
        for n in range(repeats):
            await tick_with_legacy_content(world, at + timedelta(minutes=n))


async def delivery_rows(world):
    return await db_all(world, ContentDelivery, order=ContentDelivery.id)


# --- расписание: дни 1 / 3 / 7 ----------------------------------------------------------------------------------

async def test_why_how_deep_on_program_days_1_3_7_each_exactly_once(world):
    uid = await setup(world, VEG)
    await run_days(world, START, 9)
    rows = await delivery_rows(world)
    assert [(r.role, r.day, r.program_day_index) for r in rows] == [("why", 1, 1), ("how", 3, 3), ("deep", 7, 7)]
    assert len(cards(world, "💡")) == len(cards(world, "🛠")) == len(cards(world, "🔎")) == 1
    kinds = [m.kind for m in await outbox_of(world)]
    assert kinds.count("content") == 3
    assert [e.event_key.rsplit(":", 1)[1] for e in await events_of(world, "content_queued")] == ["why", "how", "deep"]
    # карточка идёт после чек-листа своего дня: чек-лист, «Зачем», чек-лист (день 2), чек-лист (день 3), «Как» …
    texts = [t for t in texts_sent(world) if t.startswith(("<b>Чек-лист", "💡", "🛠", "🔎"))]  # без сообщений о заморозках
    assert texts[0].startswith("<b>Чек-лист") and texts[1].startswith("💡")
    assert texts[2].startswith("<b>Чек-лист") and texts[3].startswith("<b>Чек-лист") and texts[4].startswith("🛠")
    assert uid


async def test_card_texts_come_from_level_snapshot_and_content_items(world):
    await setup(world, VEG)
    await run_days(world, START, 8)
    why, how, deep = cards(world, "💡")[0], cards(world, "🛠")[0], cards(world, "🔎")[0]
    assert "Зачем: 🥦 2–3 порции овощей в день" in why
    assert "Клетчатка, сытость, витамины. Начинаем с того, что добавить, а не убрать." in why
    assert "Задание:" in how and "Овощи: 2–3 порции в день (порция — с кулак)" in how
    assert "Подготовка:" in how and "Если не получается:" in how and "1 порция в день" in how
    assert "⏳ ещё не готов: Руководство челленджа: неделя 1, 5 советов про овощи" in how
    assert 'href="https://t.me/natriumcf/3262"' in deep and "Витамины в свежих и замороженных овощах" in deep
    assert 'href="https://youtu.be/aEkzZvVy9nM"' in deep and "о чём: активность, вред ограничений" in deep


async def test_new_level_after_checkpoint_gets_cards_from_its_own_first_day(world):
    uid = await setup(world, WALK)
    async with world.session_factory() as session:
        (old_assignment,) = await session.scalars(select(Assignment).where(Assignment.user_id == uid))
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6})
    (setup_a,) = await db_all(world, Assignment, Assignment.status == "setup")
    await complete_card(world, setup_a.id)
    await run_days(world, week_start(3), 7)
    rows = await delivery_rows(world)
    assert all(row.assignment_id != old_assignment.id for row in rows)
    assert [(r.role, r.program_day_index) for r in rows] == [("why", 15), ("how", 17), ("deep", 21)]
    assert "Зачем: 🚶 Силовая мини-тренировка" in cards(world, "💡")[0]


async def test_catch_up_skips_overdue_cards_without_messages_then_new_assignment_is_normal(world):
    """После простоя бота (к первому тику контента доставлено 8 дней) карточки не лавиной: пишутся как skipped."""
    from datetime import timedelta

    from tests.factories import add_assignment

    uid = await setup(world, VEG)
    for offset in range(8):
        await world.tick(slot_of(START + timedelta(days=offset), MORNING, time(8, 30)))
    assert await delivery_rows(world) == []
    before = len(world.sends())
    await tick_with_legacy_content(world, slot_of(START + timedelta(days=8), MORNING, time(8, 30)))
    rows = await delivery_rows(world)
    assert [(r.role, r.state) for r in rows] == [("why", "skipped"), ("how", "skipped"), ("deep", "skipped")]
    assert not cards(world, "💡") and not cards(world, "🛠") and not cards(world, "🔎")
    assert [m for m in await outbox_of(world) if m.kind.startswith("content")] == []
    assert await events_of(world, "content_queued") == []
    assert len(world.sends()) - before == 1  # только чек-лист нового дня
    async with world.session_factory() as s:  # новое назначение — нормальная выдача
        await add_assignment(s, uid, "sleep.wake_window_2h", now=world.clock.now())
        await s.commit()
    await run_days(world, START + timedelta(days=9), 8)
    new = [r for r in await delivery_rows(world) if r.state == "queued"]
    assert [r.role for r in new] == ["why", "how", "deep"]
    assert len(cards(world, "💡")) == len(cards(world, "🛠")) == len(cards(world, "🔎")) == 1
    assert len([r for r in await delivery_rows(world) if r.state == "skipped"]) == 3


async def test_no_cards_for_skipped_days_without_access(world):
    uid = await setup(world, VEG, access_days=2)
    await run_days(world, START, 9)
    assert [r.role for r in await delivery_rows(world)] == ["why"]  # чек-листов дней 3 и 7 не было: карточек нет
    assert len(await world.checklists(uid)) == 2


async def test_deep_card_without_ready_materials_says_preparing(world):
    await setup(world, {"sleep.no_screens_30": {}})
    await run_days(world, START, 8)
    (deep,) = cards(world, "🔎")
    assert "Материал ещё не готов" in deep


# --- форматирование материалов ---------------------------------------------------------------------------------

def test_timecode_and_post_reference_helpers():
    assert content_service.timecode("https://youtu.be/4zRWPdjjGTQ?t=1587") == "26:27"
    assert content_service.timecode("https://youtu.be/aEkzZvVy9nM") is None
    assert content_service.timecode(None) is None
    assert content_service.post_ref("https://t.me/natriumcf/3262") == ("natriumcf", 3262)
    assert content_service.post_ref("https://example.com/x") is None


@pytest.mark.parametrize("url", [
    "https://example.invalid/t.me/test/123", "https://t.me@other.invalid/test/123",
    "https://t.me:443/test/123", "https://t.me/test/123/extra", "https://t.me/test/0",
    "https://t.me/test/2147483648", "https://t.me/test/１２３", "http://t.me/test/123",
    "https://[malformed/test/123", "javascript:alert(1)",
])
def test_rejects_malformed_or_disguised_post_links(url):
    from natrium.services.content_links import validate_url

    assert content_service.post_ref(url) is None
    with pytest.raises(ValueError):
        validate_url(url, source_type="telegram_post")


@pytest.mark.parametrize("query", ["t=³", "t=123&t=456", "t=12345678901", "t=-100"])
def test_malformed_timecode_has_no_timestamp(query):
    assert content_service.timecode(f"https://example.invalid/video?{query}") is None


async def test_podcast_with_timecode_shows_start_time(world):
    uid = await setup(world, {"sleep.wake_window_1h": {}})
    await run_days(world, START, 8)
    assert uid
    (deep,) = cards(world, "🔎")
    assert "с 26:27" in deep and "https://youtu.be/4zRWPdjjGTQ?t=1587" in deep


# --- копирование постов канала ---------------------------------------------------------------------------------

def stub_channel(world, monkeypatch, *, status="administrator", protected=False):
    request = world.rec.make_request

    async def fake_request(bot, method, timeout=None):
        if isinstance(method, GetChat):
            world.rec.calls.append(method)
            return SimpleNamespace(id=-10012345, type="channel", has_protected_content=protected)
        if isinstance(method, GetChatMember):
            world.rec.calls.append(method)
            assert (method.chat_id, method.user_id) == (-10012345, bot.id)
            return SimpleNamespace(status=status)
        return await request(bot, method, timeout=timeout)

    monkeypatch.setattr(world.rec, "make_request", fake_request)


async def copy_world(session_factory, clock, settings, *, enabled: bool, channel="@natriumcf"):
    world = await make_world(session_factory, clock, settings.model_copy(
        update={"channel_copy_enabled": enabled, "content_channel": channel},
    ))
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels=VEG, start_date=START, access_days=300)
    return world, uid


def bad_request() -> TelegramBadRequest:
    return TelegramBadRequest(method=CopyMessage(chat_id=1, from_chat_id="@natriumcf", message_id=1),
                              message="Bad Request: chat not found")


async def test_copy_enabled_and_successful_uses_copy_message(session_factory, clock, settings, monkeypatch):
    world, uid = await copy_world(session_factory, clock, settings, enabled=True)
    stub_channel(world, monkeypatch)
    await run_days(world, START, 8)
    assert [(call.from_chat_id, call.message_id, call.chat_id) for call in world.rec.sent(CopyMessage)] == [
        (-10012345, 3262, 777), (-10012345, 3092, 777),
    ]
    deep = cards(world, "🔎")[0]
    assert "Дополнительные материалы из канала" in deep
    assert "t.me/natriumcf/3262" not in deep and "t.me/natriumcf/3092" not in deep
    rows = [m for m in await outbox_of(world) if m.media == "copy"]
    assert [(row.state, row.payload["chat"], row.payload["message_id"]) for row in rows] == [
        ("sent", "@natriumcf", 3262), ("sent", "@natriumcf", 3092),
    ]
    assert not any("📎" in t for t in texts_sent(world)) and uid


async def test_copy_enabled_but_refused_falls_back_to_link(session_factory, clock, settings, monkeypatch):
    world, uid = await copy_world(session_factory, clock, settings, enabled=True)
    stub_channel(world, monkeypatch)
    world.rec.fail_next(CopyMessage, bad_request())
    await run_days(world, START, 8)
    assert [call.message_id for call in world.rec.sent(CopyMessage)] == [3262, 3092]  # каждый пост один раз
    fallback = [t for t in texts_sent(world) if t.startswith("📎")]
    assert len(fallback) == 1 and "https://t.me/natriumcf/3262" in fallback[0]
    assert [m.state for m in await outbox_of(world) if m.media == "copy"] == ["sent", "sent"] and uid


async def test_copy_disabled_sends_only_link(session_factory, clock, settings):
    world, uid = await copy_world(session_factory, clock, settings, enabled=False)
    await run_days(world, START, 8)
    assert world.rec.sent(CopyMessage) == []
    deep = cards(world, "🔎")[0]
    assert 'href="https://t.me/natriumcf/3262"' in deep and 'href="https://t.me/natriumcf/3092"' in deep
    assert all(m.media is None for m in await outbox_of(world)) and uid


@pytest.mark.parametrize(("status", "protected"), [("member", False), ("administrator", True)])
async def test_channel_without_copy_rights_only_gets_fallback(
    session_factory, clock, settings, monkeypatch, status, protected,
):
    world, _ = await copy_world(session_factory, clock, settings, enabled=True)
    stub_channel(world, monkeypatch, status=status, protected=protected)
    await run_days(world, START, 8)
    assert len(world.rec.sent(GetChat)) == 2
    assert not world.rec.sent(CopyMessage)
    first, second = [t for t in texts_sent(world) if t.startswith("📎")]
    assert 'href="https://t.me/natriumcf/3262"' in first
    assert 'href="https://t.me/natriumcf/3092"' in second


async def test_copy_permits_only_the_configured_channel(session_factory, clock, settings):
    world, _ = await copy_world(session_factory, clock, settings, enabled=True, channel="@fictional_channel")
    await run_days(world, START, 8)
    assert not world.rec.sent(GetChat) and not world.rec.sent(CopyMessage)
    deep = cards(world, "🔎")[0]
    assert 'href="https://t.me/natriumcf/3262"' in deep and 'href="https://t.me/natriumcf/3092"' in deep


async def test_stale_copy_payload_uses_fallback_when_copy_is_disabled(settings):
    from natrium.bot.outbox_sender import _deliver
    from tests.telegram import make_bot

    bot, rec = make_bot()
    row = SimpleNamespace(kind="content_post", media="copy", reply_markup=None, chat_id=123,
                          payload={"chat": "@natriumcf", "message_id": 42})
    await _deliver(bot, row, settings.model_copy(update={"channel_copy_enabled": False}))
    assert not rec.sent(GetChat) and not rec.sent(CopyMessage)
    assert 'href="https://t.me/natriumcf/42"' in rec.sent()[0].text


async def test_invalid_stored_copy_payload_has_safe_text_without_actions(settings):
    from natrium.bot.outbox_sender import _deliver
    from tests.telegram import make_bot

    bot, rec = make_bot()
    row = SimpleNamespace(kind="content_post", media="copy", reply_markup=None, chat_id=123,
                          body='<a href="javascript:alert(1)">Старый текст</a>',
                          payload={"chat": "@fictional_channel", "message_id": -1})
    await _deliver(bot, row, settings.model_copy(update={"channel_copy_enabled": True}))
    assert not rec.sent(GetChat) and not rec.sent(CopyMessage)
    assert rec.sent()[0].text == "Материал сейчас недоступен."


async def test_copy_uncertain_result_is_not_repeated(session_factory, clock, settings, monkeypatch):
    world, uid = await copy_world(session_factory, clock, settings, enabled=True)
    stub_channel(world, monkeypatch)
    world.rec.fail_next(CopyMessage, net_error())
    await run_days(world, START, 9)
    await world.tick(msk(2026, 12, 15, 9, 0))
    assert [call.message_id for call in world.rec.sent(CopyMessage)] == [3262, 3092]
    assert not any(t.startswith("📎") for t in texts_sent(world))
    assert [m.state for m in await outbox_of(world) if m.media == "copy"] == ["uncertain", "sent"] and uid


# --- недостающие материалы ------------------------------------------------------------------------------------

async def test_content_gaps_lists_preparing_items_by_level_and_library(world):
    async with world.session_factory() as s:
        rows = await content_service.content_gaps(s)
        total = await s.scalar(select(func.count()).select_from(ContentItem).where(ContentItem.status == "preparing"))
        titles = {r[3] for r in rows}
        library = [r for r in rows if r[0].startswith("библиотека")]
        levels = (await s.scalars(select(Level.key))).all()
    assert len(rows) == total > 0 and len(levels) == 26
    assert "Руководство челленджа: неделя 1, 5 советов про овощи" in titles and library
    first = next(r for r in rows if "Руководство челленджа: неделя 1, 5" in r[3])
    assert first[0] == "nutrition · уровень 1: 2–3 порции овощей в день" and first[1:3] == ("how", "guide")


async def test_missing_video_has_no_link_on_day_three_and_appears_in_gaps(world):
    await setup(world, VEG)
    async with world.session_factory() as s:
        level = await s.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        s.add(ContentItem(key="test.missing-video", level_id=level.id, topic="nutrition", role="how",
                          source_type="video", title="Учебное видео", status="ready", position=50,
                          url="https://example.invalid:99999/video"))
        await s.commit()
        assert any(row[1:] == ("how", "video", "Учебное видео") for row in await content_service.content_gaps(s))
    await run_days(world, START, 3)
    (how,) = cards(world, "🛠")
    assert "⏳ ещё не готов: Учебное видео" in how and "href=" not in how
