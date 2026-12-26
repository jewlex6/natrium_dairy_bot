"""Ученик или нет: сообщения бота, окончание по дате, контакт администратора, бессрочный доступ на экранах."""

import asyncio
from datetime import date, timedelta

import pytest
from alembic import command
from sqlalchemy import select, text, update

from natrium.bot.screens import slot_within_access
from natrium.cli import alembic_config
from natrium.models import AccessPeriod, AdminAuditEvent, BotText, UserProfile
from natrium.services.access import access_end, access_history, get_access_status
from natrium.services.admin_contact import ContactError, get_admin_contact, set_admin_contact
from natrium.services.admins import create_admin
from natrium.services import early_checklist
from natrium.services.catalog import seed_catalog
from natrium.services.checklists import next_checklist_plan
from natrium.services.students import change_term, make_student, notify_expired, remove_student
from natrium.services.survey import done_text
from tests.factories import (
    HABITS, authorization, create_user, habit_client, msk, open_page, outbox_of,
)

OPENED = "✅ Доступ открыт."
PAUSED = "⏸ Доступ на паузе. Прогресс сохранён, продолжим с того же места.\nЧтобы вернуться, напиши @natrium_test."
MSK = "Europe/Moscow"


async def act(world, action, uid, **values):
    async with world.session_factory() as s:
        result = await action(s, uid, now=world.clock.now(), admin_id=None, settings=world.settings, **values)
        await s.commit()
        return result


def texts(world):
    return [m.text for m in world.sends(777)]


async def test_opened_message_and_button(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    assert await act(world, make_student, uid, ends_at=None)
    await world.tick()
    [message] = world.sends(777)
    assert message.text.startswith(OPENED) and "Доступ до" not in message.text
    [[button]] = message.reply_markup.inline_keyboard
    assert button.web_app.url.endswith("page=onboarding")
    await world.tick()
    assert len(world.sends(777)) == 1


async def test_returned_student_keeps_progress_and_sees_term(world):
    world.clock.set(msk(2026, 12, 1, 7, 0))
    uid = await create_user(world, start_date=date(2026, 11, 30), access_days=None)
    await act(world, make_student, uid, ends_at=None)
    await world.tick(msk(2026, 12, 1, 8, 30))
    await world.tick(msk(2026, 12, 2, 8, 30))
    assert await act(world, remove_student, uid)
    await world.tick()
    assert texts(world)[-1] == PAUSED
    # пропущенные дни не выдаются задним числом
    for day in (3, 4, 5):
        await world.tick(msk(2026, 12, day, 8, 30))
    assert len(await world.checklists(uid)) == 2

    world.clock.set(msk(2026, 12, 5, 12, 0))
    await act(world, make_student, uid, ends_at=access_end(date(2027, 1, 25), MSK))
    await world.tick()
    message = world.sends(777)[-1]
    assert "программа продолжится с того же места" in message.text
    assert message.text.endswith("Доступ до 25 января 2027")
    [[button]] = message.reply_markup.inline_keyboard
    assert button.web_app.url.endswith("page=home")
    assert len(await world.checklists(uid)) == 2
    await world.tick(msk(2026, 12, 6, 8, 30))
    assert [c.program_day_index for c in await world.checklists(uid)] == [1, 2, 3]


async def test_expiry_by_date_waits_for_morning_and_is_sent_once(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await act(world, make_student, uid, ends_at=access_end(date(2026, 12, 8), MSK))
    await world.tick(msk(2026, 12, 8, 23, 59, 59))  # последний день входит в срок
    assert texts(world)[-1].startswith(OPENED) and len(world.sends(777)) == 1

    await world.tick(msk(2026, 12, 9, 0, 0))  # ровно полночь — доступа уже нет, но человека не будим
    async with world.session_factory() as s:
        assert (await get_access_status(s, uid, now=world.clock.now())).state == "expired"
    [_, pending] = await outbox_of(world, "access")
    assert pending.state == "pending" and pending.not_before == msk(2026, 12, 9, 8, 0)
    await world.tick(msk(2026, 12, 9, 7, 59))
    assert len(world.sends(777)) == 1
    await world.tick(msk(2026, 12, 9, 8, 0))
    await world.tick(msk(2026, 12, 10, 12, 0))
    assert texts(world)[1:] == [PAUSED]
    assert len(await outbox_of(world, "access")) == 2


async def test_regrant_cancels_stale_pause_message(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await act(world, make_student, uid, ends_at=access_end(date(2026, 12, 8), MSK))
    await world.tick()
    await world.tick(msk(2026, 12, 9, 0, 0))
    world.clock.set(msk(2026, 12, 9, 1, 0))
    await act(world, make_student, uid, ends_at=None)
    await world.tick(msk(2026, 12, 9, 9, 0))
    assert PAUSED not in texts(world) and len(world.sends(777)) == 2


async def test_changed_term_does_not_fire_old_one_and_replaces_unsent_message(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await act(world, make_student, uid, ends_at=access_end(date(2026, 12, 8), MSK))
    await act(world, change_term, uid, ends_at=access_end(date(2026, 12, 20), MSK))
    await world.tick()
    [message] = texts(world)
    assert message.endswith("Доступ до 20 декабря 2026")
    await world.tick(msk(2026, 12, 9, 9, 0))
    assert len(world.sends(777)) == 1


async def test_expiry_already_replaced_by_new_access_is_only_marked(world):
    uid = await create_user(world, access_days=1, levels={}, onboarded=False)
    async with world.session_factory.begin() as s:
        s.add(AccessPeriod(user_id=uid, starts_at=world.clock.now() + timedelta(days=1)))
    world.clock.advance(days=2)
    await notify_expired(world.session_factory, now=world.clock.now(), settings=world.settings)
    assert await outbox_of(world, "access") == []
    async with world.session_factory() as s:
        assert (await access_history(s, uid))[-1].expiry_notified_at == world.clock.now()


async def test_parallel_ticks_send_expiry_once(world):
    await create_user(world, access_days=1, levels={}, onboarded=False)
    world.clock.advance(days=2)
    await asyncio.gather(*(
        notify_expired(world.session_factory, now=world.clock.now(), settings=world.settings) for _ in range(3)
    ))
    assert len(await outbox_of(world, "access")) == 1


async def test_expired_period_of_other_term_is_not_notified_after_manual_removal(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await act(world, make_student, uid, ends_at=None)
    await world.tick()
    await act(world, remove_student, uid)
    await world.tick()
    world.clock.advance(days=40)
    await world.tick()
    assert texts(world).count(PAUSED) == 1


@pytest.mark.parametrize(
    ("stored", "support", "expected"),
    [
        ("boss_admin", "@natrium_test", "напиши @boss_admin."),
        (None, "@natrium_test", "напиши @natrium_test."),
        (None, None, "напиши администратору программы."),
    ],
)
async def test_contact_in_access_texts(world, stored, support, expected):
    world.settings.support_contact = support
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    async with world.session_factory.begin() as s:
        admin = await create_admin(s, "owner", "long-password-1")
        await set_admin_contact(s, stored or "", actor_id=admin.id, now=world.clock.now())
    await world.command("/start")
    assert expected in texts(world)[-1] and "пока не открыт" in texts(world)[-1]
    await act(world, make_student, uid, ends_at=None)
    await act(world, remove_student, uid)
    await world.tick()
    assert expected in texts(world)[-1] and "на паузе" in texts(world)[-1]


async def test_contact_input(world):
    async with world.session_factory.begin() as s:
        admin = await create_admin(s, "owner", "long-password-1")
        args = dict(actor_id=admin.id, now=world.clock.now())
        assert await get_admin_contact(s) is None
        for value in ("@Boss_1", "t.me/Boss_1", "https://t.me/Boss_1/"):
            assert await set_admin_contact(s, value, **args) == "Boss_1"
        for value in ("ab", "два слова", "https://example.com/name"):
            with pytest.raises(ContactError):
                await set_admin_contact(s, value, **args)
        assert await set_admin_contact(s, "  ", **args) is None
        assert await get_admin_contact(s) is None
        actions = list(await s.scalars(select(AdminAuditEvent.action)))
    assert actions == ["settings.contact", "settings.contact"]  # повтор того же значения не пишется


async def test_perpetual_access_everywhere(world, tmp_path, monkeypatch):
    world.clock.set(msk(2026, 12, 1, 7, 0))
    uid = await create_user(world, start_date=date(2026, 12, 1), access_days=None)
    await act(world, make_student, uid, ends_at=None)
    world.clock.set(msk(2027, 6, 1, 7, 0))
    async with world.session_factory.begin() as s:
        (await s.get(UserProfile, uid)).program_start_date = date(2027, 5, 31)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        home = await open_page(client, authorization(777, world.clock.now()), "home")
        assert "расписанию нет" not in str(home)
        assert any(card["title"] == "Следующий чек-лист" for card in home["cards"])
        assert (await client.get(HABITS, headers=authorization(777, world.clock.now()))).status_code == 200
    await world.tick(msk(2027, 6, 1, 8, 30))
    assert len(await world.checklists(uid)) == 1
    for command_text in ("/checklist", "/start", "/settings"):
        await world.command(command_text)
    assert all("на паузе" not in body and "пока не открыт" not in body for body in texts(world))
    async with world.session_factory() as s:
        final = await done_text(s, uid, {}, world.clock.now(), world.settings)
        plan = await next_checklist_plan(s, uid, now=world.clock.now())
        status = await get_access_status(s, uid, now=world.clock.now())
        assert plan.action == "wait" and slot_within_access(plan, status)
        assert (await early_checklist.availability(s, uid, now=world.clock.now())).reason != "unavailable"
    assert "✅ Доступ открыт." in final and "Доступ открыт до" not in final


async def test_access_texts_have_no_fixed_term(world):
    async with world.session_factory() as s:
        bodies = list(await s.scalars(select(BotText.body)))
    for phrase in ("28 дней доступа", "продлить на", "возобновить", "срок доступа"):
        assert not [body for body in bodies if phrase in body.lower()], phrase


async def test_migration_merges_extensions_keeps_gaps_and_silences_old_expiry(engine, session_factory, database_url):
    cfg = alembic_config(database_url)
    async with session_factory.begin() as s:
        await seed_catalog(s)
    await asyncio.to_thread(command.downgrade, cfg, "0032")
    try:
        async with engine.begin() as conn:
            uid = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (1) RETURNING id"))
            old = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (2) RETURNING id"))
            rows = [
                (uid, "now() - interval '100 days'", "now() - interval '72 days'"),
                (uid, "now() - interval '10 days'", "now() + interval '18 days'"),
                (uid, "now() + interval '18 days'", "now() + interval '46 days'"),  # продление из будущего
                (uid, "now() + interval '20 days'", "now() + interval '30 days'"),  # внутри цепочки
                (old, "now() - interval '40 days'", "now() - interval '12 days'"),
            ]
            for number, (user, start, end) in enumerate(rows):
                await conn.execute(text(
                    "INSERT INTO access_periods (user_id, starts_at, ends_at, days, kind, request_key) "
                    f"VALUES ({user}, {start}, {end}, 28, 'grant', 'legacy-key-{number:010d}')"
                ))
            await conn.execute(text(
                "INSERT INTO bot_texts (key, description, body) VALUES ('access.contact_line', 'старый', 'старый')"
            ))
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_factory() as s:
        periods = (await s.execute(text(
            "SELECT user_id, extract(day FROM ends_at - starts_at)::int, expiry_notified_at IS NOT NULL "
            "FROM access_periods ORDER BY user_id, starts_at"
        ))).all()
        assert [tuple(r) for r in periods] == [(uid, 28, True), (uid, 56, False), (old, 28, True)]
        assert await s.scalar(select(BotText.key).where(BotText.key == "access.contact_line")) is None

    # откат и повторная миграция проходят и с бессрочным периодом
    async with session_factory.begin() as s:
        await s.execute(update(AccessPeriod).where(AccessPeriod.user_id == old).values(ends_at=None))
    await asyncio.to_thread(command.downgrade, cfg, "0032")
    await asyncio.to_thread(command.upgrade, cfg, "head")
