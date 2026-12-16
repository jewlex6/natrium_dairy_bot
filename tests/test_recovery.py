import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import NoResultFound

from natrium.db import Base
from natrium.models import AccessPeriod, BotOutbox, DiaryAnalysisUsage, DiaryEntry, TelegramUser, UserProfile
from natrium.models.users import DeletionEvent, DeletionLogState
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.diary import EntryWrite, save_entry
from natrium.services.recovery import (
    RecoveryError, RestoreFiles, assert_reconciled, attest_source, begin_restore, export_registry, reconcile_restore,
)
from tests.factories import create_user
from tests.test_delete_data import _populate
from tests.factories import FOOD


@pytest.fixture
def recovery_files(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    files = RestoreFiles(tmp_path / "request", tmp_path / "witness", tmp_path / "registry")
    for name, path in vars(files).items():
        monkeypatch.setenv(f"NATRIUM_RESTORE_{name.upper()}", str(path))
    begin_restore(files.request)
    return files


async def _snapshot(engine):
    async with engine.connect() as conn:
        return {
            table: [dict(row) for row in (await conn.execute(select(table))).mappings()]
            for table in Base.metadata.sorted_tables
        }


async def _restore(engine, snapshot):
    async with engine.begin() as conn:
        tables = ", ".join(table.name for table in snapshot)
        await conn.execute(text(f"TRUNCATE {tables}"))
        for table, rows in snapshot.items():
            if rows:
                await conn.execute(table.insert(), rows)


async def _request(world, user_id):
    async with world.session_factory.begin() as session:
        return await request_deletion(session, user_id, world.clock)


async def _resolve(world, user_id, token, *, confirm=True, commit=True):
    async with world.session_factory() as session:
        result = await resolve_deletion(
            session, user_id, token, world.clock, confirm=confirm, default_timezone=world.settings.default_timezone,
        )
        if commit:
            await session.commit()
        return result


async def _reconcile(engine, files):
    return await reconcile_restore(engine, files, default_timezone="Europe/Moscow")


async def _rows(session, model, user_id):
    return (await session.scalars(select(model).where(model.user_id == user_id))).all()


@pytest.mark.parametrize("copy_after_restart", [False, True])
async def test_reconcile_clears_old_generation_and_preserves_other_users(
    copy_after_restart, engine, world, recovery_files,
):
    first = await create_user(world)
    second = await create_user(world, telegram_id=778)
    await _populate(world, first, 777)
    await _populate(world, second, 778)
    before = await _snapshot(engine)

    assert await _resolve(world, first, await _request(world, first))
    await world.command("/start")
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, first)
        profile.goal_long = "Новая цель"
        await save_entry(session, first, EntryWrite(
            id=str(uuid4()), date=world.clock.now().date().isoformat(), meal="Обед", **FOOD,
        ))
        session.add(BotOutbox(
            user_id=first, chat_id=777, kind="test", ref_key="new", body="Новая запись", not_before=world.clock.now(),
        ))
    after = await _snapshot(engine)
    assert await export_registry(engine, recovery_files.registry) == 1
    assert await attest_source(engine, recovery_files.request, recovery_files.witness) == 1
    await _restore(engine, after if copy_after_restart else before)

    with pytest.raises(RecoveryError):
        await assert_reconciled(engine)
    assert await _reconcile(engine, recovery_files) == (0 if copy_after_restart else 1)
    assert await _reconcile(engine, recovery_files) == 0
    await assert_reconciled(engine)

    async with world.session_factory() as session:
        user = await session.get(TelegramUser, first)
        assert user.profile_generation == 1
        assert user.recovery_id == next(row["recovery_id"] for row in before[TelegramUser.__table__] if row["id"] == first)
        for model in (DiaryEntry, BotOutbox):
            assert len(await _rows(session, model, first)) == int(copy_after_restart)
            other = (await _rows(session, model, second))[0]
            expected, = (row for row in before[model.__table__] if row["user_id"] == second)
            assert all(getattr(other, key) == value for key, value in expected.items())
        profile = await session.get(UserProfile, first)
        assert profile.diary_sessions_revoked_at >= world.clock.now()
        assert (profile.goal_long is not None) == copy_after_restart
        assert (await session.get(UserProfile, second)).diary_sessions_revoked_at is None
        access, = await _rows(session, AccessPeriod, first)
        prior_access, = (row for row in before[AccessPeriod.__table__] if row["user_id"] == first)
        assert all(getattr(access, key) == value for key, value in prior_access.items())
        assert (await session.get(DiaryAnalysisUsage, (first, world.clock.now().date()))).count == 3
        event = await session.get(DeletionEvent, 1)
        assert (event.generation, event.owner_id) == (0, user.recovery_id)

    # Новый сброс должен получить следующую позицию даже при отложенном экспорте.
    assert await _resolve(world, first, await _request(world, first))
    await assert_reconciled(engine)
    old_registry = recovery_files.registry.read_bytes()
    assert await export_registry(engine, recovery_files.registry) == 2
    await assert_reconciled(engine)
    assert await _reconcile(engine, recovery_files) == 0
    recovery_files.registry.write_bytes(old_registry)
    with pytest.raises(RecoveryError):
        await assert_reconciled(engine)


async def test_absent_owner_history_and_rolled_back_cancelled_or_expired_requests(engine, world, recovery_files):
    before = await _snapshot(engine)
    first = await create_user(world)
    second = await create_user(world, telegram_id=778)
    assert await _resolve(world, first, await _request(world, first), confirm=False)
    expired = await _request(world, first)
    world.clock.advance(minutes=5)
    assert not await _resolve(world, first, expired)
    token = await _request(world, first)
    assert await _resolve(world, first, token, commit=False)
    assert await export_registry(engine, recovery_files.registry) == 0
    other_token = await _request(world, second)
    assert all(await asyncio.gather(
        _resolve(world, first, token), _resolve(world, second, other_token),
    ))
    # Свидетельство читает источник: до повторной доставки знает о двух commit.
    assert await attest_source(engine, recovery_files.request, recovery_files.witness) == 2
    assert await export_registry(engine, recovery_files.registry) == 2
    assert await export_registry(engine, recovery_files.registry) == 2
    await _restore(engine, before)
    assert await _reconcile(engine, recovery_files) == 2
    await assert_reconciled(engine)
    async with world.session_factory() as session:
        assert list(await session.scalars(select(TelegramUser))) == []
        assert [row.position for row in await session.scalars(
            select(DeletionEvent).order_by(DeletionEvent.position)
        )] == [1, 2]
        assert (await session.get(DeletionLogState, 1)).position == 2


@pytest.mark.parametrize("damage", ["truncated", "changed", "missing", "other_contour", "world_readable", "old_nonce"])
async def test_missing_stale_modified_or_foreign_evidence_blocks(engine, world, recovery_files, damage):
    owner = await create_user(world)
    before = await _snapshot(engine)
    assert await _resolve(world, owner, await _request(world, owner))
    await export_registry(engine, recovery_files.registry)
    await attest_source(engine, recovery_files.request, recovery_files.witness)
    await _restore(engine, before)

    if damage == "missing":
        recovery_files.witness.unlink()
    elif damage == "world_readable":
        recovery_files.witness.chmod(0o644)
    elif damage == "old_nonce":
        await _reconcile(engine, recovery_files)
        await assert_reconciled(engine)
        recovery_files.request.unlink()
        begin_restore(recovery_files.request)
    else:
        data = json.loads(recovery_files.registry.read_bytes())
        if damage == "truncated":
            data["events"].clear()
        elif damage == "changed":
            data["events"][0]["event_id"] = str(uuid4())
        else:
            data["contour"] = str(uuid4())
        recovery_files.registry.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")
    for operation in (lambda: _reconcile(engine, recovery_files), lambda: assert_reconciled(engine)):
        with pytest.raises((RecoveryError, FileNotFoundError)):
            await operation()
    async with world.session_factory() as session:
        assert (await session.get(TelegramUser, owner)).profile_generation == int(damage == "old_nonce")


async def test_fresh_source_witness_cannot_reuse_receipt_from_dump(engine, world, recovery_files, monkeypatch):
    owner = await create_user(world)
    await export_registry(engine, recovery_files.registry)
    await attest_source(engine, recovery_files.request, recovery_files.witness)
    assert await _reconcile(engine, recovery_files) == 0
    old_copy = await _snapshot(engine)

    assert await _resolve(world, owner, await _request(world, owner))
    new_request = recovery_files.request.with_name("request2")
    new_witness = recovery_files.witness.with_name("witness2")
    files = RestoreFiles(new_request, new_witness, recovery_files.registry)
    begin_restore(new_request)
    await attest_source(engine, new_request, new_witness)
    await export_registry(engine, files.registry)
    monkeypatch.setenv("NATRIUM_RESTORE_REQUEST", str(new_request))
    monkeypatch.setenv("NATRIUM_RESTORE_WITNESS", str(new_witness))

    await _restore(engine, old_copy)
    with pytest.raises(RecoveryError):
        await assert_reconciled(engine)
    assert await _reconcile(engine, files) == 1
    await assert_reconciled(engine)


async def test_missing_state_does_not_reset_position_or_commit_deletion(engine, world, recovery_files):
    owner = await create_user(world)
    token = await _request(world, owner)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM deletion_log_state"))
    with pytest.raises(NoResultFound):
        await _resolve(world, owner, token)
    with pytest.raises(RecoveryError):
        await assert_reconciled(engine)
    async with world.session_factory() as session:
        assert await session.get(DeletionLogState, 1) is None
        assert (await session.get(TelegramUser, owner)).profile_generation == 0
        assert (await session.get(UserProfile, owner)).delete_data_token == token
