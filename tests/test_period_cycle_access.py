from datetime import date, time, timedelta

import pytest
from aiogram.methods import SendMessage

from natrium.bot.outbox_sender import send_outbox_message
from natrium.models import BotOutbox
from natrium.services.access import grant_access
from natrium.services.checklists import issue_checklist, open_checklists
from natrium.services.nutrition import report_delivery
from natrium.services.progression_outbox import enqueue_message
from natrium.services.schedule import EVENING, MORNING, deadline_for, slot_for
from tests.factories import create_user, msk, outbox_of
from tests.telegram import net_error, retry_after

DAY = date(2026, 12, 1)
TZ = "Europe/Moscow"
VEG = {"nutrition.vegetables": {}}


@pytest.mark.parametrize(("mode", "at"), [(MORNING, time(8, 30)), (EVENING, time(20))])
async def test_late_issue_survives_multiple_adjacent_periods(world, mode, at):
    slot = slot_for(DAY, mode, at, TZ)
    first_end = slot + timedelta(minutes=1)
    world.clock.set(first_end - timedelta(days=1))
    uid = await create_user(world, mode=mode, checklist_time=at, start_date=DAY, access_days=1, levels=VEG)
    world.clock.set(first_end - timedelta(minutes=1))
    async with world.session_factory.begin() as session:
        for n in range(2):
            extended = await grant_access(
                session, user_id=uid, request_key=f"period-cycle-extension-{n}", now=world.clock.now(), days=1,
            )
            assert extended.period.kind == "extend"
            assert extended.period.starts_at == first_end + timedelta(days=n)

    await world.tick(first_end)
    await world.tick()
    (checklist,) = await world.checklists(uid)
    assert checklist.report_date == DAY and checklist.scheduled_for == slot
    assert checklist.deadline_at == deadline_for(DAY, mode, TZ)
    assert checklist.delivery_attempts == 1


@pytest.mark.parametrize("failure", [net_error(), retry_after(600)])
async def test_expiry_stops_pending_or_uncertain_retry_but_allows_manual_open(world, failure):
    slot = slot_for(DAY, MORNING, time(8, 30), TZ)
    expires = slot + timedelta(minutes=1)
    world.clock.set(expires - timedelta(days=1))
    uid = await create_user(world, start_date=DAY, access_days=1, levels=VEG)
    world.rec.fail_next(SendMessage, failure)
    await world.tick(slot)
    (issued,) = await world.checklists(uid)
    assert issued.delivery_state in ("pending", "uncertain")
    sent_count = len(world.sends())
    await world.tick(expires)
    async with world.session_factory() as session:
        assert [cl.id for cl in await open_checklists(session, uid, now=expires)] == [issued.id]

    await world.tick(slot + timedelta(minutes=10))
    assert len(world.sends()) == sent_count
    (blocked,) = await world.checklists(uid)
    assert blocked.delivery_state == "failed"
    assert blocked.deadline_at == issued.deadline_at
    await world.command("/checklist")
    (reopened,) = await world.checklists(uid)
    assert reopened.delivery_state == "sent" and reopened.message_id is not None
    await world.tick(slot + timedelta(hours=3))
    assert not any("ещё ждёт отметок" in msg.text for msg in world.sends())
    assert (await world.checklists(uid))[0].reminder_state == "skipped"


async def test_checklist_created_before_gap_is_not_auto_delivered_after_renewal(world):
    slot = slot_for(DAY, MORNING, time(8, 30), TZ)
    expires = slot + timedelta(minutes=1)
    world.clock.set(expires - timedelta(days=1))
    uid = await create_user(world, start_date=DAY, access_days=1, levels=VEG)
    world.clock.set(slot)
    async with world.session_factory.begin() as session:
        issued = await issue_checklist(session, uid, now=world.clock.now())
        assert issued.delivery_state == "pending"
    world.clock.set(expires + timedelta(seconds=1))
    async with world.session_factory.begin() as session:
        await grant_access(session, user_id=uid, request_key="cycle-short-gap-resume", now=world.clock.now(), days=1)
    await world.tick()
    (checklist,) = await world.checklists(uid)
    assert checklist.id == issued.id and checklist.delivery_state == "failed"
    assert not world.sends()


async def test_pending_checklist_is_openable_after_renewal_before_retry(world):
    slot = slot_for(DAY, MORNING, time(8, 30), TZ)
    expires = slot + timedelta(minutes=1)
    world.clock.set(expires - timedelta(days=1))
    uid = await create_user(world, start_date=DAY, access_days=1, levels=VEG)
    world.rec.fail_next(SendMessage, retry_after(600))
    await world.tick(slot)
    (issued,) = await world.checklists(uid)
    assert issued.delivery_state == "pending"
    async with world.session_factory() as session:
        assert await open_checklists(session, uid, now=slot) == []

    renewed_at = expires + timedelta(seconds=1)
    world.clock.set(renewed_at)
    async with world.session_factory.begin() as session:
        await grant_access(session, user_id=uid, request_key="cycle-pending-gap-reopen", now=renewed_at, days=1)
    assert renewed_at < issued.next_attempt_at
    async with world.session_factory() as session:
        assert [cl.id for cl in await open_checklists(session, uid, now=renewed_at)] == [issued.id]
    await world.command("/checklist")
    (reopened,) = await world.checklists(uid)
    assert reopened.message_id is not None and reopened.sent_at == renewed_at
    assert reopened.deadline_at == issued.deadline_at

    await world.tick(issued.next_attempt_at)
    await world.tick(renewed_at + timedelta(hours=2))
    (checklist,) = await world.checklists(uid)
    assert checklist.message_id == reopened.message_id and checklist.delivery_attempts == issued.delivery_attempts
    assert checklist.reminder_state == "skipped"
    assert not any("ещё ждёт отметок" in msg.text for msg in world.sends())


async def test_reminder_for_old_delivery_does_not_resume_with_access(world):
    slot = slot_for(DAY, MORNING, time(8, 30), TZ)
    expires = slot + timedelta(minutes=1)
    world.clock.set(expires - timedelta(days=1))
    uid = await create_user(world, start_date=DAY, access_days=1, levels=VEG)
    await world.tick(slot)
    world.clock.set(expires + timedelta(seconds=1))
    async with world.session_factory.begin() as session:
        await grant_access(session, user_id=uid, request_key="cycle-reminder-renewal", now=world.clock.now(), days=1)
    await world.tick(slot + timedelta(hours=2))
    assert not any("ещё ждёт отметок" in msg.text for msg in world.sends())
    (checklist,) = await world.checklists(uid)
    assert checklist.reminder_state == "skipped" and checklist.delivery_state == "sent"


async def test_habit_scheduler_leaves_legacy_content_queued_and_sends_earned_summary(world):
    at = time(23)
    slot = slot_for(DAY, EVENING, at, TZ)
    expires = slot + timedelta(minutes=1)
    world.clock.set(expires - timedelta(days=1))
    uid = await create_user(world, mode=EVENING, checklist_time=at, start_date=DAY, access_days=1, levels=VEG)
    await world.tick(slot)
    assert not await outbox_of(world, "content")
    delivery = expires + timedelta(hours=9)
    async with world.session_factory.begin() as session:
        await enqueue_message(
            session, user_id=uid, kind="content", ref_key="legacy-content",
            body="Материал из прежней очереди", not_before=delivery,
        )
        await enqueue_message(
            session, user_id=uid, kind="week_summary", ref_key="cycle-earned-summary",
            body="Ранее поставленный итог недели", not_before=delivery,
        )

    await world.tick(delivery)
    await world.tick()
    assert [msg.text for msg in world.sends() if msg.text == "Ранее поставленный итог недели"] == [
        "Ранее поставленный итог недели",
    ]
    assert all(msg.text != "Материал из прежней очереди" for msg in world.sends())
    assert (await outbox_of(world, "content"))[0].state == "pending"
    assert (await outbox_of(world, "week_summary"))[0].state == "sent"


@pytest.mark.parametrize(("boundary", "hour", "days"), [("access", 22, 1), ("quiet", 23, 2), ("retry", 22, 2)])
async def test_report_claim_uses_time_after_owner_and_profile_locks(world, monkeypatch, boundary, hour, days):
    world.clock.set(msk(2026, 11, 30, 22, tz="UTC"))
    uid = await create_user(world, tz="UTC", access_days=days, levels={})
    async with world.session_factory.begin() as session:
        await report_delivery.set_settings(session, uid, True, "20:00", world.clock.now())
    deadline = msk(2026, 12, 1, hour, tz="UTC")
    world.clock.set(deadline - timedelta(seconds=1))
    async with world.session_factory.begin() as session:
        outbox_id = await report_delivery.prepare_report(session, uid, world.clock)
        assert outbox_id is not None
        if boundary == "retry":
            (await session.get(BotOutbox, outbox_id)).not_before = deadline

    get_profile = report_delivery.get_profile

    async def lock_across_boundary(session, user_id, *, lock=False):
        profile = await get_profile(session, user_id, lock=lock)
        assert lock
        world.clock.set(deadline)
        return profile

    monkeypatch.setattr(report_delivery, "get_profile", lock_across_boundary)
    await send_outbox_message(world.bot, world.session_factory, world.clock, outbox_id, report_user_id=uid)
    (report,) = await outbox_of(world, report_delivery.REPORT_KIND)
    if boundary == "retry":
        assert report.state == "sent" and len(world.sends()) == 1
    else:
        assert report.state == "failed" and not world.sends()
