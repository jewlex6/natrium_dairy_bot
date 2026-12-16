"""«Следующий день» (две фазы) и ночное окно демо-учеников."""

from datetime import date

from aiogram.methods import CopyMessage, EditMessageText
from sqlalchemy import update

from natrium.models import DemoState, TelegramUser
from natrium.services.demo import ALREADY_REQUESTED, request_next_day
from natrium.services.progression_outbox import enqueue_message
from tests.demo_helpers import dworld, make_demo_user  # noqa: F401
from tests.factories import (
    actions, assignments_of, authorization, create_user, habit_client, mark, msk, open_page, outbox_of,
)

START = date(2026, 11, 30)
VEG = {"nutrition.vegetables": {}, "activity.walk_20": {}}


async def demo_student(world) -> int:
    world.clock.set(msk(2026, 12, 1, 8, 0))  # доступ начинается до слота 8:30
    uid = await create_user(world, levels=VEG, start_date=START, access_days=300)
    async with world.session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(is_demo=True))
        await s.commit()
    await world.tick(msk(2026, 12, 1, 9, 0))
    return uid


async def press_next_day(world, uid: int) -> str:
    async with world.session_factory() as s:
        user = await s.get(TelegramUser, uid)
        message = await request_next_day(s, user, world.clock.now(), world.settings)
        await s.commit()
    return message


async def answer_all(world, uid: int, action: str = "d") -> None:
    cl = (await world.checklists(uid))[-1]
    for line in await world.lines(cl.id):
        await mark(world, uid, line.id, action)


async def test_seven_presses_live_a_week_and_week_summary_arrives(dworld):
    w = dworld
    uid = await demo_student(w)
    assert len(await w.checklists(uid)) == 1
    for day in range(1, 8):
        await answer_all(w, uid)
        await press_next_day(w, uid)
        await w.tick()
        cls = await w.checklists(uid)
        assert len(cls) == day + 1 and cls[-2].closed_at is not None and cls[-1].closed_at is None
        assert cls[-1].program_day_index == day + 1 and cls[-1].delivery_state == "sent"
    summaries = [m for m in w.sends() if "Итоги недели 1" in m.text]
    assert len(summaries) == 1
    assert len([m for m in w.sends() if "Чек-лист за" in m.text and "ещё ждёт" not in m.text]) == 8
    async with w.session_factory() as s:
        state = await s.get(DemoState, uid)
    assert state.next_day_requested_at is None and "Выдан чек-лист" in state.last_note


async def test_double_press_before_tick_is_one_new_checklist(dworld):
    w = dworld
    uid = await demo_student(w)
    first = await press_next_day(w, uid)
    again = await press_next_day(w, uid)
    assert first != ALREADY_REQUESTED and again == ALREADY_REQUESTED
    await w.tick()
    await w.tick()
    assert len(await w.checklists(uid)) == 2
    assert await press_next_day(w, uid) != ALREADY_REQUESTED  # после тика можно снова


async def test_closed_day_message_is_edited_without_buttons(dworld):
    w = dworld
    uid = await demo_student(w)
    (cl,) = await w.checklists(uid)
    assert cl.message_id is not None
    await answer_all(w, uid, "n")
    # не всё отмечено: оставим строку пустой, чтобы закрытие поставило «пропущено»
    await press_next_day(w, uid)
    w.rec.calls.clear()
    await w.tick()
    edits = [c for c in w.rec.sent(EditMessageText) if c.message_id == cl.message_id]
    assert edits and not edits[-1].reply_markup
    first = (await w.checklists(uid))[0]
    assert first.closed_at is not None


async def test_missed_lines_and_event_on_next_day(dworld):
    w = dworld
    uid = await demo_student(w)
    await press_next_day(w, uid)  # ничего не отмечено
    await w.tick()
    first = (await w.checklists(uid))[0]
    lines = await w.lines(first.id)
    assert {ln.answer for ln in lines} == {"missed"} and {ln.answered_by for ln in lines} == {"system"}


async def test_next_day_without_open_checklist_and_without_onboarding(dworld):
    w = dworld
    uid = await demo_student(w)
    await press_next_day(w, uid)
    await w.tick()
    await press_next_day(w, uid)
    await w.tick()
    assert len(await w.checklists(uid)) == 3  # два нажатия — два дня, каждый раз с новой датой
    bare = await make_demo_user(w, telegram_id=990_000_200)
    async with w.session_factory() as s:
        user = await s.get(TelegramUser, bare)
        try:
            await request_next_day(s, user, w.clock.now(), w.settings)
        except Exception as exc:
            assert "Онбординг не завершён" in str(exc)
        else:
            raise AssertionError("ожидали отказ")


async def test_no_access_at_slot_drops_marker_with_reason(dworld):
    w = dworld
    w.clock.set(msk(2026, 12, 1, 8, 0))
    uid = await create_user(w, levels=VEG, start_date=START, access_days=2)
    async with w.session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(is_demo=True))
        await s.commit()
    await w.tick(msk(2026, 12, 1, 9, 0))
    w.clock.set(msk(2026, 12, 4, 12, 0))  # доступ закончился
    await w.tick()
    await press_next_day(w, uid)
    await w.tick()
    async with w.session_factory() as s:
        state = await s.get(DemoState, uid)
    assert state.next_day_requested_at is None and "нет доступа" in state.last_note
    assert len(await w.checklists(uid)) == 1


# --- ночное окно ---------------------------------------------------------------------------------------------------------

async def test_night_window_releases_demo_messages_only(dworld):
    w = dworld
    w.clock.set(msk(2026, 12, 9, 23, 30))
    demo = await make_demo_user(w)
    plain = await make_demo_user(w, telegram_id=990_000_201, is_demo=False)
    morning = msk(2026, 12, 10, 8, 0)
    async with w.session_factory() as s:
        for uid in (demo, plain):
            await enqueue_message(s, user_id=uid, kind="offer", ref_key=f"night:{uid}", body=f"ночное {uid}",
                                  not_before=morning)
        await s.commit()
    await w.tick()
    sent_to = {m.chat_id for m in w.sends()}
    assert sent_to == {990_000_101}
    rows = {m.user_id: m for m in await outbox_of(w)}
    assert rows[demo].state == "sent" and rows[plain].state == "pending" and rows[plain].not_before == morning
    w.clock.set(morning)
    await w.tick()
    assert {m.chat_id for m in w.sends()} == {990_000_101, 990_000_201}


async def test_scheduler_step_is_off_without_demo_mode(world):
    """Без DEMO_MODE шаг `_demo` не выполняется: отложенное сообщение демо-ученика остаётся ждать утра."""
    world.clock.set(msk(2026, 12, 9, 23, 30))
    uid = await make_demo_user(world)
    morning = msk(2026, 12, 10, 8, 0)
    async with world.session_factory() as s:
        await enqueue_message(s, user_id=uid, kind="offer", ref_key="night:x", body="ночное", not_before=morning)
        await s.commit()
    await world.tick()
    assert world.sends() == []


async def test_demo_next_day_delivers_checklist_and_keeps_materials_in_mini_app(dworld, tmp_path, monkeypatch):
    w = dworld
    uid = await demo_student(w)  # день 1 (30.11) доставлен днём
    w.clock.set(msk(2026, 12, 1, 23, 30))
    await answer_all(w, uid)
    await press_next_day(w, uid)
    await w.tick()  # день 2

    legacy_body = "Карточка из старой очереди"
    async with w.session_factory.begin() as session:
        await enqueue_message(
            session, user_id=uid, kind="content", ref_key="demo-night-legacy-content",
            body=legacy_body, not_before=w.clock.now(),
        )

    await answer_all(w, uid)
    await press_next_day(w, uid)
    sent_before = len(w.sends())
    await w.tick()
    checklist = (await w.checklists(uid))[-1]
    assert checklist.program_day_index == 3
    assert checklist.delivery_state == "sent" and checklist.message_id is not None
    sent = w.sends()[sent_before:]
    assert sum("Чек-лист за" in message.text for message in sent) == 1
    assert all(message.text != legacy_body and not message.text.startswith(("💡", "🛠", "🔎"))
               for message in sent)
    assert not w.rec.sent(CopyMessage)
    (legacy,) = await outbox_of(w, "content")
    assert legacy.ref_key == "demo-night-legacy-content" and legacy.state == "pending"
    assert not await outbox_of(w, "content_post")

    (vegetables,) = await assignments_of(w, uid, "active", direction="nutrition")
    async with habit_client(w, tmp_path, monkeypatch) as client:
        headers = authorization(777, w.clock.now())
        tasks = await open_page(client, headers, "tasks")
        (details,) = [action for action in actions(tasks) if action.get("target") == f"card:{vegetables.id}"]
        data = await open_page(client, headers, details["page"], details["target"])

    (task,) = [card for card in data["cards"] if card.get("title") == "Задание"]
    assert task["text"] == "Овощи: порция размером с кулак в 2 приёмах пищи"
    (material,) = [card for card in data["cards"] if "Витамины в свежих и замороженных овощах" in card.get("title", "")]
    assert material["actions"] == [{"label": "Открыть материал", "url": "https://t.me/natriumcf/3262"}]
