"""Сквозная приёмка прогрессии через Telegram и Mini App: планировщик, решения и настройка карточек,
управляемое время, RecordingSession. После каждого сценария — инвариант «не больше одного active в направлении».

Переписка сценариев (тексты всех сообщений и правок с кнопками) выгружается в файл, если задана переменная
окружения NATRIUM_TRANSCRIPT (путь к файлу): `NATRIUM_TRANSCRIPT=/путь/transcript.txt pytest tests/test_progression_bot.py`.
"""

import asyncio
import os

import pytest
from datetime import time, timedelta

from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, EditMessageText, SendMessage
from sqlalchemy import select

from natrium.bot import keyboards as kb
from natrium.models import Assignment, Level, UserProfile
from natrium.services.schedule import MORNING
from tests.factories import (
    assert_single_active,
    assignments_of,
    db_all,
    create_user,
    events_of,
    msk,
    outbox_of,
    slot_of,
)
from tests.test_onboarding import buttons
from tests.factories import HABITS, actions, authorization, habit_client, open_page, submit
from tests.test_progression import WALK, offers, one_dw, setup, week_start
from tests.telegram import text_update, tg_user

VEG = {"nutrition.vegetables": {}}


# --- помощники -----------------------------------------------------------------------------------------------------

def dump(world, title: str) -> None:
    """Выгрузка переписки в файл из NATRIUM_TRANSCRIPT (дописывает раздел)."""
    path = os.environ.get("NATRIUM_TRANSCRIPT")
    if not path:
        return
    out = [f"{'=' * 78}\n{title}\n{'=' * 78}"]
    for call in world.rec.calls:
        if isinstance(call, SendMessage):
            head = "БОТ → сообщение"
        elif isinstance(call, EditMessageText):
            head = f"БОТ → правка сообщения #{call.message_id}"
        elif isinstance(call, EditMessageReplyMarkup):
            head = f"БОТ → правка кнопок #{call.message_id}"
        elif isinstance(call, AnswerCallbackQuery):
            if call.text:
                out.append(f"[всплывающий ответ] {call.text}")
            continue
        else:
            continue
        body = getattr(call, "text", None) or ""
        markup = call.reply_markup
        rows = [" | ".join(f"[{b.text}] {b.callback_data}" for b in row) for row in
                (markup.inline_keyboard if markup is not None and hasattr(markup, "inline_keyboard") else [])]
        out.append(f"--- {head}\n{body}" + ("\nКнопки:\n  " + "\n  ".join(rows) if rows else ""))
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n\n".join(out) + "\n\n")


def sent_texts(world) -> list[str]:
    return [m.text for m in world.sends()]


def idx(world, needle: str, start: int = 0) -> int:
    texts = sent_texts(world)
    return next(i for i in range(start, len(texts)) if needle in texts[i])


def last_with(world, prefix: str):
    """Последнее видимое сообщение чата с кнопкой, чей callback_data начинается с prefix → (сообщение, callback)."""
    for msg in reversed(world.rec.screen()):
        for data in buttons(msg).values():
            if data.startswith(prefix):
                return msg, data
    raise KeyError(prefix)


def edits_of(world, message_id: int) -> list[EditMessageText]:
    return [c for c in world.rec.sent(EditMessageText) if c.message_id == message_id]


def answers(world) -> list[str | None]:
    return [c.text for c in world.rec.sent(AnswerCallbackQuery)]


async def deliver_week(world, uid, week, done=None, *, close=True, at=time(8, 30)):
    """Неделя глазами пользователя: слоты чек-листов и нажатия `cl:<line>:d` по сообщениям бота."""
    left = dict(done or {})
    last = None
    for i in range(7):
        report = week_start(week) + timedelta(days=i)
        await world.tick(slot_of(report, MORNING, at))
        cl = await world.checklist(uid, report)
        if cl is None:
            continue
        last = cl
        if cl.message_id is None:
            continue
        for line in await world.lines(cl.id):
            if left.get(line.direction_code, 0) > 0 and line.answer is None:
                await world.press(f"cl:{line.id}:{'e' if line.kind == 'weekly_offplan' else 'd'}",
                                  message_id=cl.message_id)
                left[line.direction_code] -= 1
    if close and last is not None:
        await world.tick(last.deadline_at)
    return last


@pytest.fixture
async def mini_app(world, tmp_path, monkeypatch):
    async with habit_client(world, tmp_path, monkeypatch) as client:
        yield client


async def walk_card(world, mini_app, aid, *, freq=None, days=(), ad=False, param_text=None):
    """Настраивает ожидающий уровень в Mini App после чек-пойнта Telegram."""
    headers = authorization(777, world.clock.now())
    data = await open_page(mini_app, headers, "tasks", f"setup:{aid}")
    if ad:
        data = await submit(mini_app, headers, data, label="Уже делаю это")
        (assignment,) = await db_all(world, Assignment, Assignment.id == aid)
        assert assignment.already_doing
    elif freq is not None and str(freq) in {action["label"] for action in actions(data)}:
        data = await submit(mini_app, headers, data, label=str(freq))
    for index, day in enumerate(("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")):
        [action] = [action for action in actions(data) if action["label"] == day]
        if bool(action.get("selected")) != (index in days):
            data = await submit(mini_app, headers, data, label=day)
    data = await submit(mini_app, headers, data, label="Подтвердить дни")
    if param_text is not None:
        data = await submit(mini_app, headers, data, value=param_text)
    if any(action["label"] == "Пропустить" for action in actions(data)):
        data = await submit(mini_app, headers, data, label="Пропустить")
    return data


async def checkpoint_assignment(world, uid):
    from urllib.parse import parse_qs, urlsplit

    (pending,) = await assignments_of(world, uid, "setup")
    links = [
        button.web_app.url
        for message in world.sends() if "Чек-поинт" in message.text and message.reply_markup
        for row in message.reply_markup.inline_keyboard
        for button in row if button.web_app is not None
    ]
    assert any(parse_qs(urlsplit(url).query).get("page") == ["tasks"] for url in links)
    return pending.id


# --- 1. обычный чек-поинт: две недели → итог, чек-поинт, карточка, новая тема, привычка ------------------------

async def test_normal_checkpoint_through_dispatcher_card_new_theme_and_habit_check(world, mini_app):
    uid = await setup(world, VEG)
    await deliver_week(world, uid, 1, {"nutrition": 6})
    await deliver_week(world, uid, 2, {"nutrition": 6})  # tick в дедлайн дня 14 → закрытие недели 2
    assert not any("Итоги недели 2" in t for t in sent_texts(world))  # ночь: сообщения ждут 8:00
    await world.tick(msk(2026, 12, 15, 8, 0))
    s_idx, c_idx = idx(world, "Итоги недели 2"), idx(world, "Чек-поинт")
    assert s_idx < c_idx
    assert "овощей" in sent_texts(world)[c_idx] and "2–3 порции белка в день" in sent_texts(world)[c_idx]

    aid = await checkpoint_assignment(world, uid)
    settled = await walk_card(world, mini_app, aid, freq=6, days=range(6))
    assert settled["notice"] == "Новое задание начнётся с недели 3"
    assert [a.status for a in await assignments_of(world, uid, "scheduled")] == ["scheduled"]
    await assert_single_active(world, uid)
    assert not any(t for t in sent_texts(world)[c_idx + 1:] if "Овощи" in t and "Новое задание" in t)

    # неделя 3: первый чек-лист уже с новым заданием, старое — в закреплённых
    await world.tick(slot_of(week_start(3), MORNING, time(8, 30)))
    first = await world.checklist(uid, week_start(3))
    assert "Белок: 2–3 порции в день" in world.sends()[-1].text and "Овощи" not in world.sends()[-1].text
    assert [ln.kind for ln in await world.lines(first.id)] == ["daily"]
    veg, shop = await assignments_of(world, uid, "closed", "active")
    assert (veg.status, veg.close_reason, veg.ended_week) == ("closed", "consolidated", 3)
    await deliver_week(world, uid, 3, {"nutrition": 6})
    await world.tick(msk(2026, 12, 22, 8, 0))
    # итог недели 3 и проверка привычки в следующем сообщении
    h_idx = idx(world, "Держится ли это сейчас", idx(world, "Итоги недели 3"))
    assert "2–3 порции овощей в день" in sent_texts(world)[h_idx]
    assert "на прошлой неделе" not in sent_texts(world)[idx(world, "Итоги недели 3")]  # другое задание — без сравнения
    habit_msg, habit_cb = last_with(world, "hc:")
    assert sorted(v.rsplit(":", 1)[1] for v in buttons(habit_msg).values()) == ["n", "s", "y"]
    await world.press(habit_cb.rsplit(":", 1)[0] + ":y", message_id=habit_msg.id)
    assert "держится ✅" in edits_of(world, habit_msg.id)[-1].text and edits_of(world, habit_msg.id)[-1].reply_markup is None
    await assert_single_active(world, uid)
    dump(world, "Сценарий 1. Обычный чек-поинт: две недели, итог, чек-поинт, карточка, новая тема, проверка привычки")


# --- 2. ускоренный путь, включая недельный уровень ------------------------------------------------------------------

async def test_accelerated_path_with_already_doing_on_cards_including_weekly_level(world, mini_app):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    await deliver_week(world, uid, 1, {"activity": 6})
    await world.tick(msk(2026, 12, 8, 8, 0))
    assert (await one_dw(world, uid, 1, "activity")).outcome == "checkpoint"  # одна неделя
    aid = await checkpoint_assignment(world, uid)
    await walk_card(world, mini_app, aid, ad=True, days=[0])  # strength_mini: «Уже делаю это» → дни
    await deliver_week(world, uid, 2, {"activity": 1})
    await world.tick(msk(2026, 12, 15, 8, 0))
    row = await one_dw(world, uid, 2, "activity")
    assert (row.level_key, row.accelerated, row.outcome) == ("activity.strength_mini", True, "checkpoint")
    # следующий уровень — ежедневная прогулка
    aid = await checkpoint_assignment(world, uid)
    await walk_card(world, mini_app, aid, ad=True, days=range(6))
    await deliver_week(world, uid, 3, {"activity": 6})
    row = await one_dw(world, uid, 3, "activity")
    assert (row.level_key, row.accelerated, row.outcome) == ("activity.walk_30", True, "checkpoint")
    await assert_single_active(world, uid)


# --- 3. предложение частоты ----------------------------------------------------------------------------------------------

async def test_frequency_offer_edits_message_and_counter_changes_from_next_week(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await deliver_week(world, uid, 1, {"activity": 3})
    await deliver_week(world, uid, 2, {"activity": 3})
    await world.tick(msk(2026, 12, 15, 8, 0))
    msg, _ = last_with(world, "po:")
    (offer,) = await offers(world, uid, "raise_frequency")
    assert sorted(buttons(msg).values()) == sorted(f"po:{offer.id}:{o}" for o in ("f:4", "f:5", "stay"))
    await world.press(f"po:{offer.id}:f:5", message_id=msg.id)
    done = edits_of(world, msg.id)[-1]
    assert "5 из 7 дней" in done.text and "со следующей недели" in done.text and done.reply_markup is None
    assert [o.status for o in await offers(world, uid)] == ["answered"]
    await world.tick(slot_of(week_start(3), MORNING, time(8, 30)))
    assert "из 5 на неделе" in world.sends()[-1].text
    await assert_single_active(world, uid)


# --- 4. План Б через предложение --------------------------------------------------------------------------------------

async def test_low_performance_offer_plan_b_line_in_next_checklist(world):
    uid = await setup(world, WALK)
    await deliver_week(world, uid, 1, {"activity": 1})
    await deliver_week(world, uid, 2, {"activity": 1})
    await world.tick(msk(2026, 12, 15, 8, 0))
    msg, _ = last_with(world, "po:")
    (offer,) = await offers(world, uid, "low_performance")
    await world.press(f"po:{offer.id}:plan_b", message_id=msg.id)
    assert "План Б" in edits_of(world, msg.id)[-1].text
    await world.tick(slot_of(week_start(3), MORNING, time(8, 30)))
    assert "План Б: 10 минут" in world.sends()[-1].text
    assert (await one_dw(world, uid, 3, "activity")).plan_b is True
    await assert_single_active(world, uid)


# --- 5. проверка привычек: два «нет» подряд, советы, возврат ------------------------------------------------------------

async def test_habit_checks_two_nos_offer_tips_then_return_defers_current_task(world, mini_app):
    uid = await setup(world, VEG)
    await deliver_week(world, uid, 1, {"nutrition": 6})
    await deliver_week(world, uid, 2, {"nutrition": 6})
    await world.tick(msk(2026, 12, 15, 8, 0))
    aid = await checkpoint_assignment(world, uid)
    await walk_card(world, mini_app, aid, freq=6, days=range(6))
    await deliver_week(world, uid, 3, {"nutrition": 6})
    await world.tick(msk(2026, 12, 22, 8, 0))
    msg3, cb = last_with(world, "hc:")
    await world.press(cb.rsplit(":", 1)[0] + ":n", message_id=msg3.id)
    assert "не держится ➖" in edits_of(world, msg3.id)[-1].text
    assert await offers(world, uid, "habit_slipping") == []  # одно «нет» — ещё не повод

    await deliver_week(world, uid, 4, {})  # неделя без выполнений: закрытие недели → вторая проверка
    await world.tick(msk(2026, 12, 29, 8, 0))
    msg4, cb4 = last_with(world, "hc:")
    assert msg4.id != msg3.id
    before = len(world.sends())
    await world.press(cb4.rsplit(":", 1)[0] + ":n", message_id=msg4.id)
    # предложение пришло сразу, а не ждёт тика
    slipping = world.sends()[before:]
    assert len(slipping) == 1 and "не держится" in slipping[0].text
    (offer,) = await offers(world, uid, "habit_slipping", "open")
    assert sorted(buttons_of(slipping[0])) == sorted([f"po:{offer.id}:tips", f"po:{offer.id}:return"])
    await world.tick()  # планировщик не дублирует сообщение
    assert len([t for t in sent_texts(world) if "не держится. Это поправимо" in t]) == 1
    (row,) = await outbox_of(world, "offer")
    assert row.state == "sent"

    offer_msg = last_with(world, "po:")[0]
    await world.press(f"po:{offer.id}:tips", message_id=offer_msg.id)
    tips = edits_of(world, offer_msg.id)[-1]
    assert "Материалы" in tips.text and "ещё не готов" in tips.text and "https://t.me/natriumcf/3262" in tips.text
    assert [b.callback_data for r in tips.reply_markup.inline_keyboard for b in r] == [f"po:{offer.id}:return"]
    await world.press(f"po:{offer.id}:return", message_id=offer_msg.id)
    assert "вернётся в чек-лист со следующей недели" in edits_of(world, offer_msg.id)[-1].text
    (ret,) = await assignments_of(world, uid, "scheduled")
    assert ret.return_of_assignment_id is not None
    await world.tick(slot_of(week_start(5), MORNING, time(8, 30)))
    assert "Овощи" in world.sends()[-1].text and "Белок" not in world.sends()[-1].text
    (deferred,) = await assignments_of(world, uid, "deferred")
    assert deferred.level_snapshot["key"] == "nutrition.protein"
    assert (await events_of(world, "habit_returned"))
    await assert_single_active(world, uid)
    dump(world, "Сценарий 5. Проверка привычек: два «нет», предложение сразу, советы, возврат")


def buttons_of(sent) -> list[str]:
    return [b.callback_data for row in sent.reply_markup.inline_keyboard for b in row]


# --- 6. карточка завершена в начатой неделе → новое задание сразу ----------------------------------------------------------

async def test_card_completed_in_started_week_applies_immediately_and_redraws_checklist(world, mini_app):
    uid = await setup(world, {"activity.walk_30": {}})
    await deliver_week(world, uid, 1, {"activity": 6})
    await deliver_week(world, uid, 2, {"activity": 6})
    await world.tick(msk(2026, 12, 15, 8, 0))
    await world.tick(msk(2026, 12, 15, 8, 30))  # первый чек-лист недели 3 выдан (со старым заданием)
    day1 = await world.checklist(uid, week_start(3))
    assert day1.message_id and "Прогулка 30" in world.sends()[-1].text
    world.clock.set(msk(2026, 12, 15, 10, 0))  # до дедлайна дня 1
    aid = await checkpoint_assignment(world, uid)
    result = await walk_card(world, mini_app, aid, freq=6, days=range(6))
    assert result["notice"] == "Новое задание уже действует"
    redrawn = edits_of(world, day1.message_id)
    assert redrawn and "Прогулка 45" in redrawn[-1].text and "Прогулка 30" not in redrawn[-1].text
    (line,) = await world.lines(day1.id)
    assert line.assignment_id == aid
    old = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "activity.walk_30"))[0]
    assert (old.status, old.close_reason) == ("closed", "replaced")
    assert (await one_dw(world, uid, 3, "activity")).level_key == "activity.walk_45"
    await assert_single_active(world, uid)


# --- 7. мини-челлендж ------------------------------------------------------------------------------------------------------------

async def test_mini_challenge_button_marks_once_and_repeat_says_already(world):
    uid = await setup(world, WALK)
    await deliver_week(world, uid, 1, {"activity": 6})
    await world.tick(msk(2026, 12, 8, 8, 0))
    msg, data = last_with(world, "mc:")
    assert data == "mc:1"
    # кнопка итогов недели открывает список новым сообщением
    await world.press(data, message_id=msg.id, markup=msg.reply_markup)
    listing = world.rec.screen()[-1]
    assert listing.id != msg.id and buttons(listing) == {"Отметить: 🚶 Активность": "mc:1:activity"}
    await world.press("mc:1:activity", message_id=listing.id)
    assert answers(world)[-1] == "Челлендж отмечен! 🎯"
    assert buttons(next(m for m in world.rec.screen() if m.id == listing.id)) == {}
    await world.press("mc:1:activity", message_id=listing.id)
    assert answers(world)[-1] == "Уже отмечено."
    await world.press("mc:9", message_id=msg.id)
    assert answers(world)[-1] == "Этот челлендж уже неактуален."
    assert len(await events_of(world, "challenge_completed")) == 1
    await assert_single_active(world, uid)


# --- 8. повторное открытие ожидающей карточки ----------------------------------------------------------------------------------------

async def test_pending_card_reopens_from_checklist_button_and_foreign_user_is_ignored(world, mini_app):
    uid = await setup(world, VEG)
    await deliver_week(world, uid, 1, {"nutrition": 6})
    await deliver_week(world, uid, 2, {"nutrition": 6})
    await world.tick(msk(2026, 12, 15, 8, 0))
    (pending,) = await assignments_of(world, uid, "setup")
    before = len(world.sends())
    await world.dp.feed_update(world.bot, text_update(kb.BTN_CHECKLIST, tg_user(777)))
    tail = world.sends()[before:]
    assert "ждёт настройки" in tail[-1].text
    assert tail[-1].reply_markup.inline_keyboard[0][0].web_app is not None

    await create_user(world, telegram_id=888, levels={})
    target = f"setup:{pending.id}"
    owner = authorization(777, world.clock.now())
    other = authorization(888, world.clock.now())
    params = {"page": "tasks", "target": target}
    assert (await mini_app.get(HABITS, headers=other, params=params)).status_code == 404
    screen = await open_page(mini_app, owner, "tasks", target)
    assert "2–3 порции белка в день" in str(screen)
    [token] = [a["action"] for a in actions(screen) if a["label"] == "4"]
    assert (await mini_app.post(HABITS, headers=other, json={"action": token})).status_code == 409
    await walk_card(world, mini_app, pending.id, freq=4, days=[0, 1, 2, 3])
    finished = await mini_app.get(HABITS, headers=owner, params=params)
    assert finished.status_code == 200
    [card] = finished.json()["cards"]  # кнопку «Назад» рисует фронтенд, сервер её карточкой не добавляет
    assert card["title"] == "2–3 порции белка в день"
    (assignment,) = await db_all(world, Assignment, Assignment.id == pending.id)
    assert assignment.status in ("active", "scheduled")
    expected = (
        "Задание уже действует" if assignment.status == "active"
        else f"Начало на неделе {assignment.starts_program_week}"
    )
    assert card["text"] == expected
    assert not card.get("actions")
    assert (await mini_app.get(HABITS, headers=other, params=params)).status_code == 404
    assert (await mini_app.post(HABITS, headers=owner, json={"action": token})).status_code == 409
    await assert_single_active(world, uid)


# --- 9. повторные и параллельные tick и нажатия ---------------------------------------------------------------------------------------

async def test_parallel_ticks_and_repeated_presses_make_no_duplicates(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await deliver_week(world, uid, 1, {"activity": 3})
    await deliver_week(world, uid, 2, {"activity": 3})
    await asyncio.gather(world.tick(msk(2026, 12, 15, 8, 0)), world.tick(), world.tick())
    await world.tick()
    assert len([t for t in sent_texts(world) if "Итоги недели 2" in t]) == 1
    assert len([t for t in sent_texts(world) if "Две недели подряд получается" in t]) == 1
    assert all(m.state == "sent" for m in await outbox_of(world))
    msg, _ = last_with(world, "po:")
    (offer,) = await offers(world, uid, "raise_frequency")
    await asyncio.gather(*(world.press(f"po:{offer.id}:f:4", message_id=msg.id) for _ in range(3)))
    await world.press(f"po:{offer.id}:f:5", message_id=msg.id)
    assert [e.payload["option"] for e in await events_of(world, "frequency_changed")] == ["f:4"]
    assert answers(world).count("Ответ уже сохранён.") == 3
    (a,) = await assignments_of(world, uid, "active")
    assert a.pending_terms == {"personal_per_week": 4, "from_week": 3}
    await assert_single_active(world, uid)


# --- карточка с вводом параметра текстом после онбординга ----------------------------------------------------------------------------------

async def test_new_level_card_with_text_param_schedules_without_onboarding_flow(world, mini_app):
    from natrium.services import assignments as asg

    uid = await setup(world, {"sleep.wake_window_2h": {}})
    async with world.session_factory() as s:  # карточка уровня «Стабильный отбой» (требует время отбоя)
        level = await s.scalar(select(Level).where(Level.key == "sleep.consistent_bedtime"))
        a = await asg.create_next_assignment(s, uid, level)
        await s.commit()
        aid = a.id
    await world.press(f"pc:{aid}")
    before = len(world.sends())
    result = await walk_card(world, mini_app, aid, freq=6, days=range(6), param_text="23:00")
    (a,) = await db_all(world, Assignment, Assignment.id == aid)
    assert a.status == "scheduled" and a.params["bedtime"] == "23:00"
    assert len(world.sends()) == before  # итог — правкой карточки; онбординг не продолжается
    assert result["notice"].startswith("Новое задание начнётся с недели")
    profile = (await db_all(world, UserProfile, UserProfile.user_id == uid))[0]
    assert profile.awaiting_input is None and profile.onboarding_step == "done"
    await assert_single_active(world, uid)
