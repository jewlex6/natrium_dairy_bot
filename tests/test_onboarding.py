from datetime import date, time

from sqlalchemy import select

from natrium.models import Assignment, UserProfile
from tests.factories import create_user, msk
from tests.factories import HABITS, actions, authorization, field, habit_client, open_page, submit
from tests.telegram import text_update, tg_user


def last(world):
    """Последнее созданное или отредактированное сообщение бота."""
    return world.rec.timeline[-1]


def buttons(msg) -> dict[str, str]:
    if msg.reply_markup is None or not hasattr(msg.reply_markup, "inline_keyboard"):
        return {}
    return {b.text: b.callback_data for row in msg.reply_markup.inline_keyboard for b in row if b.callback_data is not None}


async def say(world, text: str, telegram_id: int = 777) -> int:
    """Пользователь пишет текст; возвращает id его сообщения."""
    update = text_update(text, tg_user(telegram_id))
    await world.dp.feed_update(world.bot, update)
    return update.message.message_id


async def profile(world, uid=None) -> UserProfile:
    async with world.session_factory() as s:
        return (await s.scalars(select(UserProfile))).one() if uid is None else await s.get(UserProfile, uid)


async def to_initial_assignments(client, headers):
    data = await open_page(client, headers, "onboarding")
    data = await submit(client, headers, data, value="Europe/Moscow")
    data = await submit(client, headers, data, label="Утром за вчера")
    data = await submit(client, headers, data, value="08:30")
    data = await submit(client, headers, data, value="Хочу <b>больше</b> энергии")
    return await submit(client, headers, data, label="Пропустить")


async def test_end_to_end_onboarding_to_first_checklist_and_summary(world, tmp_path, monkeypatch):
    world.clock.set(msk(2026, 12, 8, 12))
    uid = await create_user(world, levels={}, onboarded=False)
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await to_initial_assignments(client, headers)
        for frequency, days, param, prep in (
            ("4", ("Пн", "Вт", "Ср", "Чт"), None, "Сделано"),
            ("Уже делаю это", ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб"), "07:00", "Пропустить"),
            ("3", ("Вт", "Чт", "Сб"), None, "Пропустить"),
        ):
            data = await submit(client, headers, data, label="Настроить задание")
            data = await submit(client, headers, data, label=frequency)
            assert not any(action["label"] == "Подтвердить дни" for action in actions(data))
            for day in days:
                data = await submit(client, headers, data, label=day)
            data = await submit(client, headers, data, label="Подтвердить дни")
            if param:
                bad = await client.post(HABITS, headers=headers, json={"action": field(data)["action"], "value": "99:00"})
                assert bad.status_code == 422
                data = await submit(client, headers, data, value=param)
            data = await submit(client, headers, data, label=prep)
        assert data["page"] == "home"

    saved = await profile(world, uid)
    assert saved.onboarding_step == "done" and saved.onboarding_completed_at is not None
    assert saved.checklist_time == time(8, 30) and saved.program_start_date == date(2026, 12, 8)
    assert saved.goal_long == "Хочу <b>больше</b> энергии" and saved.goal_short is None
    async with world.session_factory() as session:
        assignments = {a.direction_code: a for a in await session.scalars(select(Assignment))}
    assert {a.status for a in assignments.values()} == {"active"}
    assert assignments["nutrition"].prep_step_done_at is not None
    assert assignments["sleep"].already_doing

    await world.tick(msk(2026, 12, 9, 8, 30))
    [checklist] = await world.checklists(uid)
    lines = await world.lines(checklist.id)
    assert checklist.message_id is not None and len(lines) == 3
    for line, answer in zip(lines, ("d", "n", "d"), strict=True):
        await world.press(f"cl:{line.id}:{answer}", message_id=checklist.message_id)
    assert [line.answer for line in await world.lines(checklist.id)] == ["done", "not_today", "done"]
    assert len([m for m in world.sends() if m.text.startswith("<b>Итог дня")]) == 1


async def test_onboarding_resumes_after_app_restart_and_rejects_old_actions(world, tmp_path, monkeypatch):
    await create_user(world, levels={}, onboarded=False)
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, headers, "onboarding")
        token = field(data)["action"]
        await submit(client, headers, data, value="Asia/Kathmandu")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, headers, "onboarding")
        data = await submit(client, headers, data, label="Утром за вчера")
        assert field(data)["type"] == "time"
        stale = await client.post(HABITS, headers=headers, json={"action": token, "value": "UTC"})
        assert stale.status_code == 409
    saved = await profile(world)
    assert saved.timezone == "Asia/Kathmandu" and saved.onboarding_step == "time"
