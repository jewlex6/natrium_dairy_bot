"""Этап 21.5: цель недели в открытых чек-листах, завершение чек-листа, ночное сообщение и мелкие правила."""

import asyncio
import io
from datetime import date, time, timedelta

import pytest
from aiogram.methods import AnswerCallbackQuery, SendMessage
from PIL import Image, ImageDraw
from sqlalchemy import select, update

from natrium.bot.handlers.trainer import trainer_screen
from natrium.bot.text_limits import utf16_len
from natrium.models import (
    Assignment, BotOutbox, BotText, Level, PointsLedger, StreakDay, TelegramUser, Trainer, UserEvent, UserProfile,
)
from natrium.services import assignments as asg
from natrium.services import checklists
from natrium.services.checklists import issue_checklist, mark_line, week_done_counts
from natrium.services.progression import apply_now, schedule_assignment, sync_direction_lines
from natrium.services.rewards import rebuild_rewards
from natrium.services.schedule import EVENING, MORNING, parse_time
from natrium.services.stage_image import _title_lines, render_stage_image
from natrium.services.students import make_student, remove_student
from tests.factories import create_user, db_all, mark, msk, slot_of
from tests.telegram import net_error, retry_after
from tests.test_workout_types import issue as issue_typed
from tests.test_workout_types import setup as setup_typed

VEG = "nutrition.vegetables"
SPORT = "activity.additional_training"
NOV28, NOV30, DEC1 = date(2026, 11, 28), date(2026, 11, 30), date(2026, 12, 1)
AT = time(8, 30)


def action_for(line) -> str:
    return "e" if line.kind == "weekly_offplan" else "d"


async def line_of(world, checklist_id, direction):
    return next((x for x in await world.lines(checklist_id) if x.direction_code == direction), None)


async def switch_to_evening(world, uid):
    async with world.session_factory.begin() as s:
        profile = await s.get(UserProfile, uid)
        profile.checklist_mode, profile.checklist_time = EVENING, time(21, 0)


async def overlap(world, *, veg=False):
    """Цель 2, одна отметка есть; чек-листы за 30 ноября (утренний) и 1 декабря (вечерний) открыты оба."""
    world.clock.set(msk(2026, 11, 27, 7, 0))
    levels = {SPORT: {"frequency": 2, "days": [0, 1]}, **({VEG: {}} if veg else {})}
    uid = await create_user(world, mode=MORNING, checklist_time=AT, start_date=NOV28, levels=levels)
    await world.tick(slot_of(NOV28, MORNING, AT))
    first = await line_of(world, (await world.checklist(uid, NOV28)).id, "activity")
    assert (await mark(world, uid, first.id, action_for(first))).status == "ok"
    await world.tick(slot_of(NOV30, MORNING, AT))
    world.clock.set(msk(2026, 12, 1, 10, 0))
    await switch_to_evening(world, uid)
    return uid


async def open_second(world, uid):
    await world.tick(msk(2026, 12, 1, 21, 0))
    old, new = await world.checklist(uid, NOV30), await world.checklist(uid, DEC1)
    assert old.closed_at is None and new.closed_at is None
    return old, new


async def activity_counted(world, uid, week=1):
    async with world.session_factory() as s:
        counts = await week_done_counts(s, uid, week)
        return sum(counts.get(a.id, 0) for a in await asg.active_assignments(s, uid) if a.direction_code == "activity")


async def points(world, uid, *reasons):
    where = [PointsLedger.user_id == uid]
    if reasons:
        where.append(PointsLedger.reason.in_(reasons))
    return sum(p.points for p in await db_all(world, PointsLedger, *where))


def message_of(world, cl):
    return next(m for m in world.rec.screen() if m.id == cl.message_id)


# --- A1. цель недели ----------------------------------------------------------------------------------

async def test_goal_removes_row_from_other_open_checklist(world):
    uid = await overlap(world)
    old, new = await open_second(world, uid)
    old_line = await line_of(world, old.id, "activity")

    await world.press(f"cl:{old_line.id}:{action_for(old_line)}", message_id=old.message_id)

    assert await activity_counted(world, uid) == 2
    assert await points(world, uid, "weekly_done") == 40
    assert await world.lines(new.id) == []
    shown = message_of(world, new)  # перерисован: не один заголовок и без кнопок
    assert "Отмечать нечего: цель недели выполнена." in shown.text and "cl:" not in str(shown.reply_markup)
    after = await world.checklist(uid, DEC1)
    assert after.completed_at is not None  # обязательных строк нет: только отметка, без очков и итога
    assert not await db_all(world, PointsLedger, PointsLedger.checklist_id == new.id)
    assert not await db_all(world, BotOutbox, BotOutbox.ref_key == f"day_summary:{new.id}")


async def test_goal_completes_other_checklist_with_queued_summary(world):
    uid = await overlap(world, veg=True)
    old, new = await open_second(world, uid)
    veg = await line_of(world, new.id, "nutrition")
    await mark(world, uid, veg.id, "d")
    old_line = await line_of(world, old.id, "activity")

    result = await mark(world, uid, old_line.id, action_for(old_line))

    assert result.redraw_checklist_ids == [new.id]
    assert [(x.direction_code, x.position) for x in await world.lines(new.id)] == [("nutrition", 1)]
    assert (await world.checklist(uid, DEC1)).completed_at is not None
    assert await db_all(world, PointsLedger, PointsLedger.event_key == f"pts:filled:{new.id}")
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert row.ref_key == f"day_summary:{new.id}" and row.not_before == world.clock.now()
    assert "Итог дня" in row.body and "сделано 1 из 1" in row.body


async def test_already_issued_row_is_refused_with_goal_met(world, monkeypatch):
    uid = await overlap(world)
    old, new = await open_second(world, uid)
    old_line, new_line = await line_of(world, old.id, "activity"), await line_of(world, new.id, "activity")

    async def keep(*args):
        return []

    with monkeypatch.context() as patch:  # строка, оставшаяся с прежней версии
        patch.setattr(checklists, "_drop_goal_lines", keep)
        await mark(world, uid, old_line.id, action_for(old_line))
    before = await points(world, uid)

    await world.press(f"cl:{new_line.id}:{action_for(new_line)}", message_id=new.message_id)

    assert world.rec.sent(AnswerCallbackQuery)[-1].text == "Цель недели уже выполнена"
    assert await points(world, uid) == before and await activity_counted(world, uid) == 2
    assert await world.lines(new.id) == []
    assert "Отмечать нечего" in message_of(world, new).text


@pytest.mark.parametrize("action", ["f", "p"])
async def test_refusal_and_postpone_after_goal_are_not_recorded(world, monkeypatch, action):
    uid = await overlap(world)
    old, new = await open_second(world, uid)
    old_line, new_line = await line_of(world, old.id, "activity"), await line_of(world, new.id, "activity")
    assert new_line.kind == "weekly_planned"

    async def keep(*args):
        return []

    with monkeypatch.context() as patch:
        patch.setattr(checklists, "_drop_goal_lines", keep)
        await mark(world, uid, old_line.id, action_for(old_line))

    assert (await mark(world, uid, new_line.id, action)).status == "goal_met"
    assert await world.lines(new.id) == []
    assert not await db_all(world, UserEvent, UserEvent.line_id == new_line.id)


async def test_parallel_marks_of_two_checklists_count_once(world):
    uid = await overlap(world)
    old, new = await open_second(world, uid)
    lines = [await line_of(world, c.id, "activity") for c in (old, new)]

    results = await asyncio.gather(*(mark(world, uid, x.id, action_for(x)) for x in lines))

    assert sorted(r.status for r in results) == ["goal_met", "ok"]
    assert await activity_counted(world, uid) == 2 and await points(world, uid, "weekly_done") == 40


async def test_checklist_issued_during_mark_does_not_exceed_goal(world):
    uid = await overlap(world)
    old = await world.checklist(uid, NOV30)
    old_line = await line_of(world, old.id, "activity")
    world.clock.set(msk(2026, 12, 1, 21, 0))

    async with world.session_factory() as issuing:
        assert await issue_checklist(issuing, uid, now=world.clock.now()) is not None  # ещё не закоммичен
        marking = asyncio.create_task(mark(world, uid, old_line.id, action_for(old_line)))
        await asyncio.sleep(0.5)
        await issuing.commit()
    assert (await asyncio.wait_for(marking, 10)).status == "ok"

    new = await world.checklist(uid, DEC1)
    for line in await world.lines(new.id):
        assert (await mark(world, uid, line.id, action_for(line))).status == "goal_met"
    assert await activity_counted(world, uid) == 2 and await points(world, uid, "weekly_done") == 40


@pytest.mark.parametrize(("third", "closes"), [("strength", False), ("other", True)])
async def test_workout_composition_decides_the_goal(world, third, closes):
    uid, aid = await setup_typed(world)
    for day in range(2):
        _, line = await issue_typed(world, uid, day)
        await mark(world, uid, line.id, action_for(line), workout_type="strength")
    old, old_line = await issue_typed(world, uid, 2)
    world.clock.set(msk(2026, 12, 3, 10, 0))
    await switch_to_evening(world, uid)
    await world.tick(msk(2026, 12, 3, 21, 0))
    new = await world.checklist(uid, date(2026, 12, 3))
    assert old.closed_at is None and len(await world.lines(new.id)) == 1

    result = await mark(world, uid, old_line.id, action_for(old_line), workout_type=third)

    assert result.status == "ok"
    assert (await world.lines(new.id) == []) is closes


# --- A2. одно завершение для отметки и перепривязки ---------------------------------------------------

async def waiting_for_sport(world, *, telegram_id=777):
    """Открытый чек-лист: овощи отмечены, плановая тренировка ждёт ответа."""
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, telegram_id=telegram_id, mode=MORNING, start_date=NOV30,
                            levels={VEG: {}, SPORT: {"frequency": 2, "days": [0, 3]}})
    await world.tick(slot_of(NOV30, MORNING, AT))
    cl = await world.checklist(uid, NOV30)
    await mark(world, uid, (await line_of(world, cl.id, "nutrition")).id, "d")
    return uid, await world.checklist(uid, NOV30)


async def unplan_sport(world, uid):
    """Дни тренировок убраны: строка становится необязательной, перепривязка завершает чек-лист."""
    async with world.session_factory.begin() as s:
        await s.execute(update(Assignment).where(Assignment.user_id == uid, Assignment.direction_code == "activity")
                        .values(planned_weekdays=[]))
        await apply_now(s, uid, world.clock.now(), directions=["activity"])


async def test_resync_completes_checklist_once_like_a_mark(world):
    uid, cl = await waiting_for_sport(world)
    before = await points(world, uid)

    await unplan_sport(world, uid)

    done = await world.checklist(uid, NOV30)
    assert done.completed_at == world.clock.now() and done.summary_state is None
    assert await points(world, uid) == before + 5
    assert [e.kind for e in await db_all(world, UserEvent, UserEvent.event_key == f"checklist_completed:{cl.id}")]
    assert [d.status for d in await db_all(world, StreakDay, StreakDay.user_id == uid)] == ["filled"]
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert row.ref_key == f"day_summary:{cl.id}" and row.not_before == world.clock.now()
    assert "Новое достижение" in row.body  # достижение дня в итоге, а не отдельным сообщением
    assert not await db_all(world, BotOutbox, BotOutbox.kind == "achievement")

    await unplan_sport(world, uid)
    total = await points(world, uid)
    async with world.session_factory.begin() as s:
        await rebuild_rewards(s, uid, world.clock.now())
    assert total == before + 5 == await points(world, uid)
    await world.tick()
    await world.tick()
    assert sum("Итог дня" in (m.text or "") for m in world.rec.sent(SendMessage)) == 1


async def test_resync_by_scheduler_waits_for_morning(world):
    uid, cl = await waiting_for_sport(world)
    world.clock.set(msk(2026, 12, 1, 23, 30))
    async with world.session_factory.begin() as s:
        await s.execute(update(Assignment).where(Assignment.user_id == uid, Assignment.direction_code == "activity")
                        .values(planned_weekdays=[]))
        await sync_direction_lines(s, uid, 1, "activity", world.clock.now(), immediate=False)
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert row.not_before == msk(2026, 12, 2, 8, 0)


async def test_resync_without_required_rows_only_stamps(world):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, mode=MORNING, start_date=NOV30, levels={SPORT: {"frequency": 2, "days": [0, 3]}})
    await world.tick(slot_of(NOV30, MORNING, AT))

    await unplan_sport(world, uid)

    cl = await world.checklist(uid, NOV30)
    assert cl.completed_at is not None
    assert not await db_all(world, PointsLedger, PointsLedger.user_id == uid)
    assert not await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert not await db_all(world, UserEvent, UserEvent.event_key == f"checklist_completed:{cl.id}")


async def test_undelivered_checklist_left_without_rows_is_not_sent(world):
    world.clock.set(msk(2026, 11, 27, 7, 0))
    uid = await create_user(world, mode=MORNING, start_date=NOV28, levels={SPORT: {"frequency": 2, "days": [0, 1]}})
    await world.tick(slot_of(NOV28, MORNING, AT))
    first = await world.checklist(uid, NOV28)
    (line,) = await world.lines(first.id)
    assert (await mark(world, uid, line.id, action_for(line))).status == "ok"
    world.clock.set(slot_of(date(2026, 11, 29), MORNING, AT))
    async with world.session_factory.begin() as s:  # выдан, но ещё не отправлен; не первый день недели
        cl = await issue_checklist(s, uid, now=world.clock.now())
        assert cl.delivery_state == "pending"
    async with world.session_factory.begin() as s:
        a = await s.scalar(select(Assignment).where(Assignment.user_id == uid))
        a.personal_per_week = a.target_per_week = 1  # цель уже выполнена первой отметкой
        await sync_direction_lines(s, uid, 1, "activity", world.clock.now())

    cl = await world.checklist(uid, date(2026, 11, 29))
    assert await world.lines(cl.id) == [] and cl.delivery_state == "sent" and cl.message_id is None
    sends = len(world.rec.sent(SendMessage))
    await world.tick()
    assert not any("Отмечать нечего" in m.text for m in world.rec.sent(SendMessage)[sends:])


async def test_mark_and_new_assignment_in_parallel_do_not_deadlock(world, monkeypatch):
    real = checklists.record_event

    async def slow(*args, **kwargs):
        # Отметка уже держит чек-лист, но ещё не сослалась на назначение: соседняя транзакция успевает начать.
        await asyncio.sleep(0.3)
        return await real(*args, **kwargs)

    for n in range(4):
        world.clock.set(msk(2026, 11, 30, 9, 0))
        uid = await create_user(world, telegram_id=1000 + n, mode=MORNING, start_date=NOV30,
                                levels={VEG: {}, SPORT: {"frequency": 2, "days": [0, 3]}})
        await world.tick(slot_of(NOV30, MORNING, AT))
        cl = await world.checklist(uid, NOV30)
        line = await line_of(world, cl.id, "nutrition")
        async with world.session_factory.begin() as s:
            level = await s.scalar(select(Level).where(Level.key == "sleep.wake_window_2h"))
            a = await asg.create_setup_assignment(s, uid, level)
            a.setup_step = "done"
            a.params = {"wake_time": "07:00"}
            aid = a.id

        async def schedule():
            await asyncio.sleep(0.1)
            async with world.session_factory.begin() as s:
                await schedule_assignment(s, await s.get(Assignment, aid), now=world.clock.now())

        with monkeypatch.context() as patch:
            patch.setattr(checklists, "record_event", slow)
            results = await asyncio.wait_for(
                asyncio.gather(mark(world, uid, line.id, "d"), schedule(), return_exceptions=True), 20)
        assert not [r for r in results if isinstance(r, BaseException)], results
        assert {x.direction_code for x in await world.lines(cl.id)} == {"nutrition", "activity", "sleep"}


# --- итог дня не теряется при лимите частоты ----------------------------------------------------------

async def one_line(world):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, mode=MORNING, start_date=NOV30, levels={VEG: {}})
    await world.tick(slot_of(NOV30, MORNING, AT))
    cl = await world.checklist(uid, NOV30)
    (line,) = await world.lines(cl.id)
    return uid, cl, line


def summaries(world):
    return [m.text for m in world.rec.timeline if "Итог дня" in m.text]


async def test_rate_limited_summary_is_sent_from_queue(world):
    uid, cl, line = await one_line(world)
    world.rec.fail_next(SendMessage, retry_after(7))

    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)

    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")
    assert row.state == "pending" and row.not_before == world.clock.now() + timedelta(seconds=7)
    assert row.last_error == "TelegramRetryAfter" and not summaries(world)
    world.clock.advance(seconds=8)
    await world.tick()
    await world.tick()
    assert summaries(world) == [row.body]


async def test_summary_retried_at_night_does_not_wait_for_morning(world):
    uid, cl, line = await one_line(world)
    world.clock.set(msk(2026, 12, 1, 23, 30))
    world.rec.fail_next(SendMessage, retry_after(7))
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    world.clock.advance(seconds=8)
    await world.tick()
    assert len(summaries(world)) == 1


async def test_uncertain_summary_is_not_repeated(world):
    uid, cl, line = await one_line(world)
    world.rec.fail_next(SendMessage, net_error())
    await world.press(f"cl:{line.id}:d", message_id=cl.message_id)
    assert (await world.checklist(uid, NOV30)).summary_state == "uncertain"
    assert not await db_all(world, BotOutbox, BotOutbox.kind == "day_summary")


# --- A3. ночное сообщение о паузе ---------------------------------------------------------------------

async def access(world, action, uid, **values):
    async with world.session_factory.begin() as s:
        await action(s, uid, now=world.clock.now(), admin_id=None, settings=world.settings, **values)


async def test_access_removed_at_night_is_told_in_the_morning(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    uid = await create_user(world, levels={VEG: {}}, tz="Asia/Vladivostok")
    world.clock.set(msk(2026, 12, 2, 2, 0, tz="Asia/Vladivostok"))
    await access(world, remove_student, uid)
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "access")
    assert row.not_before == msk(2026, 12, 2, 8, 0, tz="Asia/Vladivostok")


async def test_access_returned_before_morning_hides_pause(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    uid = await create_user(world, levels={VEG: {}})
    world.clock.set(msk(2026, 12, 2, 2, 0))
    await access(world, remove_student, uid)
    await access(world, make_student, uid, ends_at=None)
    (row,) = await db_all(world, BotOutbox, BotOutbox.kind == "access")
    assert row.not_before == world.clock.now()  # осталось только сообщение об открытии


# --- A5, A7, A8 ---------------------------------------------------------------------------------------

async def trainer_with_students(world, count):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    async with world.session_factory.begin() as s:
        trainer = Trainer(username="coach_one", telegram_id=555)
        s.add(trainer)
        await s.flush()
        for n in range(count):
            s.add(TelegramUser(telegram_id=2000 + n, first_name="💪" * 64, last_name="🥦" * 64,
                               username=f"student_{n:02}", trainer_id=trainer.id, created_at=world.clock.now(),
                               last_seen_at=world.clock.now()))
        return trainer.id


async def test_trainer_screen_fits_telegram_limit_in_utf16(world):
    trainer_id = await trainer_with_students(world, 30)
    async with world.session_factory() as s:
        body = await trainer_screen(s, trainer_id)
    assert utf16_len(body) <= 4096 and "💪" in body and "ещё" in body


async def test_trainer_screen_with_one_huge_line_still_says_how_many(world):
    trainer_id = await trainer_with_students(world, 3)
    async with world.session_factory.begin() as s:
        await s.merge(BotText(key="trainer.student_line", body="{name} " + "я" * 5000))
    async with world.session_factory() as s:
        body = await trainer_screen(s, trainer_id)
    assert "ещё 3" in body and utf16_len(body) <= 4096


@pytest.mark.parametrize("raw", ["٠٨:٣٠", "８:30", "08:3०"])
def test_time_accepts_only_ascii_digits(raw):
    assert parse_time(raw) is None


PAYLOAD = {
    "title": "Этап 1 · Фундамент", "subtitle": "Недели 1–4", "days_done": 20, "days_total": 28,
    "days_label": "Заполнено 20 из 28", "directions": [{"title": "Питание", "value": "20 раз", "level": "Уровень 1"}],
    "checkpoints_head": "Чек-поинты", "checkpoints": ["Овощи", "Подъём", "Прогулка"],
    "stats": [{"label": "Очки", "value": "900"}] * 4, "brand": "Натриум",
}


@pytest.mark.parametrize("title", [
    "Этап 5 · Очень длинное название этапа, которое не помещается в одну крупную строку картинки",
    "Этап 5 · " + "Сверхдлинноеслово" * 8,
    " ".join(["Этап"] * 80),
])
def test_long_stage_title_does_not_move_the_picture(title):
    def below_title(value):
        image = Image.open(io.BytesIO(render_stage_image({**PAYLOAD, "title": value}))).convert("RGB")
        return image.crop((0, 130, 1080, 1080)), image.crop((1080 - 72 + 1, 56, 1080, 130))

    short, long = below_title(PAYLOAD["title"]), below_title(title)
    assert long[0].tobytes() == short[0].tobytes()  # всё ниже заголовка на месте
    assert long[1].tobytes() == short[1].tobytes()  # и заголовок не вылезает за правое поле


@pytest.mark.parametrize(("length", "size", "count"), [(18, 64, 1), (27, 52, 1), (30, 42, 1), (42, 30, 1), (60, 30, 2)])
def test_stage_title_shrinks_step_by_step(length, size, count):
    draw = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    title = "Этап 1 · Фундамент и привычки на каждый день недели для всей семьи"[:length]
    lines, font = _title_lines(draw, title, 952)
    assert (font.size, len(lines)) == (size, count)
    assert " ".join(lines) == title.strip() and all(draw.textlength(line, font=font) <= 952 for line in lines)
