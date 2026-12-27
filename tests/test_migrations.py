import asyncio
from datetime import date, timedelta
from decimal import Decimal
from importlib import import_module
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import bindparam, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import natrium.models  # noqa: F401
from natrium.cli import alembic_config
from natrium.db import Base
from natrium.models import (
    ActivityEntry, DiaryAnalysisOperation, DiaryAnalysisUsage, DiaryDraft, DiaryEntry, DiaryEntryItem,
    DiaryGoals, NutritionDraft, NutritionGoalVersion, NutritionProfile, NutritionReportSettings, SavedDish,
    TelegramUser,
)
from natrium.models.users import DeletionLogState
from natrium.services.catalog import seed_catalog
from natrium.services.diary import Entry, EntryWrite, list_entries, save_entry
from natrium.services.rewards import rebuild_rewards
from natrium.services.nutrition.goals import get_state
from natrium.services.nutrition.reconcile import reconcile


async def _tables(url: str) -> set[str]:
    eng = create_async_engine(url, poolclass=NullPool)
    async with eng.connect() as conn:
        rows = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        result = {r[0] for r in rows}
    await eng.dispose()
    return result


async def _diff(url: str):
    eng = create_async_engine(url, poolclass=NullPool)
    async with eng.connect() as conn:
        diff = await conn.run_sync(
            lambda sync: compare_metadata(MigrationContext.configure(sync, opts={"compare_type": True}), Base.metadata)
        )
    await eng.dispose()
    return diff


async def _legacy_user(session, telegram_id: int) -> int:
    return await session.scalar(
        text("INSERT INTO telegram_users (telegram_id) VALUES (:telegram_id) RETURNING id"),
        {"telegram_id": telegram_id},
    )


async def test_0020_backfills_distinct_ids_and_starts_at_generation_zero(database_url, engine, session_factory):
    cfg = alembic_config(database_url)
    await asyncio.to_thread(command.downgrade, cfg, "0019")
    try:
        async with session_factory.begin() as session:
            ids = [await _legacy_user(session, telegram_id) for telegram_id in (33101, 33102)]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_factory.begin() as session:
        first, second = [await session.get(TelegramUser, user_id) for user_id in ids]
        newcomer = TelegramUser(telegram_id=33103)
        session.add(newcomer)
        await session.flush()
        assert len({first.recovery_id, second.recovery_id, newcomer.recovery_id}) == 3
        assert all(user.recovery_id.version == 4 for user in (first, second, newcomer))
        assert first.profile_generation == second.profile_generation == newcomer.profile_generation == 0
        state = await session.get(DeletionLogState, 1)
        assert state.contour_id.version == 4
        assert state.position == state.exported_position == 0
        assert state.reconciled_nonce is None
    assert await _diff(database_url) == []
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM telegram_users WHERE telegram_id BETWEEN 33101 AND 33103"))


@pytest.mark.usefixtures("engine")
async def test_clean_upgrade_downgrade_and_no_drift(database_url):
    loop = asyncio.get_running_loop()
    cfg = alembic_config(database_url)
    # env.py вызывает asyncio.run, поэтому alembic запускаем в отдельном потоке
    await loop.run_in_executor(None, command.downgrade, cfg, "base")
    assert await _tables(database_url) == {"alembic_version"}
    await loop.run_in_executor(None, command.upgrade, cfg, "head")
    expected = {t.name for t in Base.metadata.sorted_tables} | {"alembic_version"}
    assert await _tables(database_url) == expected
    assert await _diff(database_url) == [], "модели и миграции разошлись"


async def test_upgrade_0010_preserves_goals_and_entries(database_url, session_factory):
    cfg = alembic_config(database_url)
    goals = {"kcal": 1987.5, "protein": 101.25, "fat": 65.2, "carbs": 245}
    entry_id = uuid4()
    entry = {
        "id": str(entry_id), "date": "2026-11-09", "meal": "Обед", "name": "Рис", "grams": 145.5,
        "per100": {"kcal": 200, "protein": 10.5, "fat": 4.2, "carbs": 30},
    }
    second_entry = {**entry, "id": str(uuid4()), "grams": 62.5,
                    "per100": {"kcal": 80, "protein": 3.1, "fat": 1.7, "carbs": 14.2}}
    other_entry = {**entry, "grams": 37.5,
                   "per100": {"kcal": 240, "protein": 8.4, "fat": 12, "carbs": 15}}

    await asyncio.to_thread(command.downgrade, cfg, "0010")
    try:
        async with session_factory.begin() as session:
            first_id = await _legacy_user(session, 101)
            second_id = await _legacy_user(session, 102)
            session.add_all([
                DiaryGoals(user_id=first_id, data=goals),
            ])
            insert_legacy = text(
                "INSERT INTO diary_entries (user_id, id, data) VALUES (:user_id, :id, :data)"
            ).bindparams(bindparam("data", type_=JSONB))
            await session.execute(insert_legacy, [
                {"user_id": first_id, "id": entry_id, "data": entry},
                {"user_id": first_id, "id": UUID(second_entry["id"]), "data": second_entry},
                {"user_id": second_id, "id": entry_id, "data": other_entry},
            ])
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_factory() as session:
        versions = (await session.scalars(select(NutritionGoalVersion.version))).all()
        assert versions == [1]
        row = await session.get(NutritionGoalVersion, (first_id, 1))
        assert (row.effective_date, row.source, row.method, row.profile_version, row.data) == (
            date.min, "manual", None, None, goals,
        )
        assert (await session.get(DiaryGoals, first_id)).data == goals
        assert (await session.get(DiaryEntry, (first_id, entry_id))).data == entry
        assert (await session.get(DiaryEntry, (second_id, entry_id))).data == other_entry
        assert (await session.get(DiaryEntry, (first_id, entry_id))).revision == 1
        components = (await session.scalars(select(DiaryEntryItem))).all()
        assert len(components) == 3
        assert all(part.id.version == 4 and part.source == "legacy" and part.position == 0 for part in components)
        rows = await (await session.connection()).run_sync(lambda conn: list(reconcile(conn)))
        assert len(rows) == 2
        for user_id, count, row, amounts in zip(
            (first_id, second_id), (2, 1), rows,
            (("208", "341", "17.215", "7.1735", "52.525"), ("37.5", "90", "3.15", "4.5", "5.625")),
            strict=True,
        ):
            assert (row["user_id"], row["day"], row["before_count"], row["after_count"], row["mismatch"]) == (
                user_id, date(2026, 11, 9), count, count, False,
            )
            for key, amount in zip(("grams", "kcal", "protein", "fat", "carbs"), amounts, strict=True):
                assert row[f"before_{key}"] == row[f"after_{key}"] == Decimal(amount)
        assert await session.get(NutritionProfile, first_id) is None
        state = await get_state(session, first_id, date(2026, 11, 9))
        assert state.model_dump(mode="json") == {
            "profile": None, "version": 0, "goalVersion": 1, "goals": goals, "source": "manual",
            "history": [{"effectiveDate": "0001-01-01", "goals": goals}],
        }
        other = await get_state(session, second_id, date(2026, 11, 9))
        assert other.goals is None and other.goalVersion == 0 and other.history == []


async def test_upgrade_0013_moves_legacy_forms_and_expires_old_buttons(database_url, session_factory):
    cfg = alembic_config(database_url)
    per100 = {"kcal": 200, "protein": 10.5, "fat": 4.2, "carbs": 30}
    aggregate = {
        "id": str(uuid4()), "date": "2026-11-09", "meal": "Обед", "name": "Рис",
        "grams": 145.5, "per100": per100,
    }
    composed = {
        **aggregate, "id": str(uuid4()), "revision": 0,
        "items": [{
            "id": str(uuid4()), "name": "Рис", "source": "ai", "estimated": True,
            "grams": 145.5, "per100": per100,
        }],
    }
    cases = {
        9101: ({"phase": "preview", "entry": aggregate}, 2),
        9102: ({"phase": "mass", "entry": composed, "after": 42}, 1),
        9103: ({"phase": "busy", "meal": "Обед"}, 1),
        9104: ({"phase": "home"}, 1),
        9105: ({"phase": "preview", "entry": {"name": "Неполная форма"}}, 1),
        9106: ({"phase": "preview", "entry": composed}, 31),
    }
    await asyncio.to_thread(command.downgrade, cfg, "0012")
    ids = {}
    try:
        async with session_factory.begin() as session:
            now = await session.scalar(select(func.now()))
            for telegram_id, (data, minutes) in cases.items():
                user_id = ids[telegram_id] = await _legacy_user(session, telegram_id)
                session.add(DiaryDraft(
                    user_id=user_id, data={**data, "token": "f" * 32},
                    updated_at=now - timedelta(minutes=minutes),
                ))
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    async with session_factory() as session:
        for telegram_id, (old, minutes) in cases.items():
            navigation = await session.get(DiaryDraft, ids[telegram_id])
            draft = await session.get(NutritionDraft, ids[telegram_id])
            if old["phase"] == "home":
                assert navigation.data == {**old, "token": "f" * 32}
            else:
                assert navigation.data == {
                    "phase": "home", "token": navigation.data["token"], "legacy_notice": True,
                }
                assert len(navigation.data["token"]) == 32 and navigation.data["token"] != "f" * 32
            if telegram_id == 9101:
                entry = EntryWrite.model_validate(draft.entry)
                assert entry.model_dump(exclude={"revision", "items"}) == aggregate and entry.revision == 0
                [component] = entry.items
                assert (component.source, component.estimated, component.name, component.grams) == (
                    "ai", True, aggregate["name"], aggregate["grams"],
                )
                assert component.per100.model_dump() == per100
            elif telegram_id == 9102:
                assert draft.entry == composed
            else:
                assert draft is None
            if draft is not None:
                assert draft.id.version == 4 and draft.version == 1
                assert draft.expires_at == now + timedelta(minutes=30 - minutes)

    await asyncio.to_thread(command.downgrade, cfg, "0012")
    try:
        async with session_factory() as session:
            restored = await session.get(DiaryDraft, ids[9102])
            assert restored.data["phase"] == "preview" and restored.data["entry"] == composed
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_0014_downgrade_preserves_food_drafts_and_quota(database_url, session_factory, clock):
    cfg = alembic_config(database_url)
    per100 = {"kcal": 90, "protein": 2, "fat": 3, "carbs": 12}
    day = clock.now().date()
    entry = EntryWrite(
        id=str(uuid4()), name="Блюдо", grams=200, per100=per100, date=day.isoformat(), meal="Обед",
        revision=0, items=[
            {"id": str(uuid4()), "name": source, "grams": 50, "per100": per100,
             "source": source, "estimated": source == "reference"}
            for source in ("label", "reference", "manual", "legacy")
        ],
    )
    operation_id = uuid4()
    async with session_factory.begin() as session:
        user = TelegramUser(telegram_id=101)
        session.add(user)
        await session.flush()
        user_id = user.id
        saved = await save_entry(session, user_id, entry)
        session.add_all([
            DiaryAnalysisUsage(user_id=user_id, day=day, count=3),
            DiaryAnalysisOperation(user_id=user_id, operation_id=operation_id, created_at=clock.now()),
            NutritionDraft(user_id=user_id, id=uuid4(), version=2, expires_at=clock.now() + timedelta(minutes=20),
                           entry=saved.model_dump(mode="json")),
        ])
    assert "diary_analysis_operations" in await _tables(database_url)
    assert await _diff(database_url) == []

    await asyncio.to_thread(command.downgrade, cfg, "0013")
    expected = saved.model_dump(mode="json")
    for part in expected["items"][:2]:
        part["source"] = "ai"
    try:
        assert "diary_analysis_operations" not in await _tables(database_url)
        async with session_factory.begin() as session:
            [row] = await list_entries(session, user_id)
            assert row.model_dump(mode="json") == expected
            draft = await session.get(NutritionDraft, user_id)
            assert (draft.version, draft.entry) == (2, expected)
            assert (await session.get(DiaryAnalysisUsage, (user_id, day))).count == 3
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await session.execute(text("UPDATE diary_entry_items SET source = 'label'"))
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    async with session_factory() as session:
        assert await session.get(DiaryAnalysisOperation, (user_id, operation_id)) is None
        assert (await session.get(DiaryAnalysisUsage, (user_id, day))).count == 3
    assert await _diff(database_url) == []


async def test_0015_roundtrip_preserves_0014_entry_and_removes_templates(database_url, session_factory):
    cfg = alembic_config(database_url)
    dish_id = uuid4()
    per100 = {"kcal": 90, "protein": 2, "fat": 3, "carbs": 12}
    items = [{
        "id": str(uuid4()), "name": "Рис", "grams": 50, "per100": per100,
        "source": "label", "estimated": True,
    }]
    saved = Entry(
        id=str(uuid4()), name="Рис", grams=50, per100=per100, date="2026-11-09", meal="Обед",
        revision=1, items=items,
    )

    await asyncio.to_thread(command.downgrade, cfg, "0014")
    try:
        assert "saved_dishes" not in await _tables(database_url)
        async with session_factory.begin() as session:
            user_id = await _legacy_user(session, 101)
            entry_id = UUID(saved.id)
            await session.execute(text("""
                INSERT INTO diary_entries (user_id, id, report_date, revision, data)
                VALUES (:user_id, :entry_id, :day, :revision, :data)
            """).bindparams(bindparam("data", type_=JSONB)), {
                "user_id": user_id, "entry_id": entry_id, "day": date.fromisoformat(saved.date),
                "revision": saved.revision, "data": saved.model_dump(exclude={"items", "revision"}),
            })
            await session.execute(text("""
                INSERT INTO diary_entry_items
                    (user_id, entry_id, id, position, name, grams, per100, source, estimated)
                VALUES (:user_id, :entry_id, :id, 0, :name, :grams, :per100, :source, :estimated)
            """).bindparams(bindparam("per100", type_=JSONB)), {
                **items[0], "id": UUID(items[0]["id"]), "user_id": user_id, "entry_id": entry_id,
            })

        await asyncio.to_thread(command.upgrade, cfg, "head")
        async with session_factory.begin() as session:
            assert await list_entries(session, user_id) == [saved]
            session.add(SavedDish(user_id=user_id, id=dish_id, name="Рис", version=1, items=items))
        async with session_factory() as session:
            assert (await session.get(SavedDish, (user_id, dish_id))).items == items
        assert await _diff(database_url) == []

        await asyncio.to_thread(command.downgrade, cfg, "0014")
        assert "saved_dishes" not in await _tables(database_url)
        async with session_factory() as session:
            assert await list_entries(session, user_id) == [saved]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    async with session_factory() as session:
        assert await session.get(SavedDish, (user_id, dish_id)) is None
        assert await list_entries(session, user_id) == [saved]


async def test_0016_roundtrip_preserves_existing_goal_versions(database_url, session_factory):
    cfg = alembic_config(database_url)
    day = date(2026, 12, 7)
    activity_id = uuid4()
    macros = {"kcal": 1987.5, "protein": 101.25, "fat": 65.2, "carbs": 245}
    legacy_insert = text(
        "INSERT INTO nutrition_goal_versions (user_id, version, effective_date, source, method, data) "
        "VALUES (:user_id, :version, :day, :source, :method, :data)"
    ).bindparams(bindparam("data", type_=JSONB))
    previous_rows = text(
        "SELECT version, effective_date, source, method, data "
        "FROM nutrition_goal_versions WHERE user_id = :user_id ORDER BY version"
    )
    await asyncio.to_thread(command.downgrade, cfg, "0015")
    try:
        async with session_factory.begin() as session:
            user_id = await session.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (101) RETURNING id"))
            await session.execute(legacy_insert, [
                {"user_id": user_id, "version": 1, "day": day - timedelta(days=1),
                 "source": "manual", "method": None, "data": macros},
                {"user_id": user_id, "version": 2, "day": day,
                 "source": "calculated", "method": "ambal-average-v1", "data": {**macros, "kcal": 2100}},
            ])
            before = (await session.execute(previous_rows, {"user_id": user_id})).all()

        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert await _diff(database_url) == []
        async with session_factory.begin() as session:
            assert (await session.execute(previous_rows, {"user_id": user_id})).all() == before
            assert (await session.get(NutritionGoalVersion, (user_id, 2))).activity_context is None
            assert await session.scalar(select(func.count()).select_from(ActivityEntry)) == 0
            session.add_all([
                NutritionGoalVersion(
                    user_id=user_id, version=3, effective_date=day, source="calculated",
                    method="ambal-daily-v1", data=macros, activity_context={"weight_kg": 80, "goal": "maintain"},
                ),
                ActivityEntry(
                    id=activity_id, user_id=user_id, version=1, local_date=day,
                    data={"kind": "run", "minutes": 30, "intensity": "moderate"},
                ),
            ])
        async with session_factory() as session:
            assert (await session.get(NutritionGoalVersion, (user_id, 3))).activity_context == {
                "weight_kg": 80, "goal": "maintain",
            }
            assert (await session.get(ActivityEntry, (user_id, "manual", activity_id))).local_date == day

        await asyncio.to_thread(command.downgrade, cfg, "0015")
        assert "activity_entries" not in await _tables(database_url)
        async with session_factory() as session:
            rows = (await session.execute(previous_rows, {"user_id": user_id})).all()
            assert rows[:2] == before
            assert (rows[2].method, rows[2].data) == ("ambal-daily-v1", macros)
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    assert await _diff(database_url) == []
    async with session_factory() as session:
        assert await session.get(ActivityEntry, (user_id, "manual", activity_id)) is None
        assert (await session.get(NutritionGoalVersion, (user_id, 3))).activity_context is None


async def test_0017_roundtrip_keeps_other_outbox_messages(database_url, session_factory, clock):
    cfg = alembic_config(database_url)
    insert_outbox = text("""
        INSERT INTO bot_outbox (user_id, chat_id, kind, ref_key, body, not_before, state)
        VALUES (:user_id, 101, :kind, :ref_key, :body, :now, 'pending')
        RETURNING id, user_id, chat_id, kind, ref_key, body, not_before, state
    """)
    read_outbox = text("""
        SELECT id, user_id, chat_id, kind, ref_key, body, not_before, state
        FROM bot_outbox ORDER BY id
    """)
    now = clock.now()
    await asyncio.to_thread(command.downgrade, cfg, "0016")
    try:
        async with session_factory.begin() as session:
            user_id = await _legacy_user(session, 101)
            ordinary = (await session.execute(insert_outbox, {
                "user_id": user_id, "kind": "offer", "ref_key": "offer:old", "body": "Предложение", "now": now,
            })).one()
        await asyncio.to_thread(command.upgrade, cfg, "0017")
        assert "nutrition_report_settings" in await _tables(database_url)
        async with session_factory.begin() as session:
            assert (await session.execute(read_outbox)).all() == [ordinary]
            assert await session.scalar(
                text("SELECT user_id FROM nutrition_report_settings WHERE user_id = :user_id"),
                {"user_id": user_id},
            ) is None
            await session.execute(text("""
                INSERT INTO nutrition_report_settings (user_id, enabled, delivery_time, changed_at)
                VALUES (:user_id, true, TIME '20:00', :now)
            """), {"user_id": user_id, "now": now})
            report = (await session.execute(insert_outbox, {
                "user_id": user_id, "kind": "nutrition_report",
                "ref_key": f"nutrition_report:{user_id}:2026-12-08", "body": "Срез", "now": now,
            })).one()
            assert (await session.execute(read_outbox)).all() == [ordinary, report]
        await asyncio.to_thread(command.downgrade, cfg, "0016")
        assert "nutrition_report_settings" not in await _tables(database_url)
        async with session_factory() as session:
            assert (await session.execute(read_outbox)).all() == [ordinary]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    assert await _diff(database_url) == []
    async with session_factory() as session:
        assert await session.get(NutritionReportSettings, user_id) is None
        assert (await session.execute(read_outbox)).all() == [ordinary]


async def test_0018_preserves_legacy_answers_and_accepts_variant_step(database_url, session_factory, clock):
    from natrium.services.catalog import seed_catalog

    cfg = alembic_config(database_url)
    async with session_factory.begin() as session:
        await seed_catalog(session)  # модель каталога знает схему head, поэтому сидируем до отката
    await asyncio.to_thread(command.downgrade, cfg, "0017")
    now = clock.now()
    try:
        async with session_factory.begin() as session:
            # Уровень из старого каталога отсутствует при чистом seed новой версии.
            await session.execute(text("""
                INSERT INTO levels (key, direction_code, position, tier, title, task_text,
                    checklist_template, cadence, target_per_week, day_mode, plan_b_text, why_text)
                SELECT 'activity.three_activities', direction_code, 10, tier, title, task_text,
                    checklist_template, cadence, 3, day_mode, plan_b_text, why_text
                FROM levels WHERE key = 'activity.combined_training'
            """))
            uid = await session.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (101) RETURNING id"))
            aid = await session.scalar(text("""
                INSERT INTO assignments (user_id, direction_code, level_id, level_snapshot, setup_step)
                SELECT :uid, 'activity', id, '{}', 'done' FROM levels WHERE key = :key
                RETURNING id
            """), {"uid": uid, "key": "activity.three_activities"})
            assert aid is not None
            cid = await session.scalar(text("""
                INSERT INTO checklists (
                    user_id, report_date, mode, timezone, scheduled_for, deadline_at,
                    program_day_index, program_week, week_day, chat_id
                ) VALUES (:uid, :day, 'morning', 'UTC', :now, :now, 1, 1, 1, 101)
                RETURNING id
            """), {"uid": uid, "day": now.date(), "now": now})
            await session.execute(text("""
                INSERT INTO checklist_lines (
                    checklist_id, assignment_id, direction_code, position, kind, required, text,
                    answer, answered_at, answered_by
                ) VALUES (:cid, :aid, 'activity', 1, 'weekly_planned', true, 'История', 'done', :now, 'user')
            """), {"cid": cid, "aid": aid, "now": now})
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    async with session_factory.begin() as session:
        answer = (await session.execute(text("""
            SELECT answer, answered_at, answered_by, workout_type FROM checklist_lines WHERE checklist_id = :cid
        """), {"cid": cid})).one()
        assert tuple(answer) == ("done", now, "user", None)
        await session.execute(text("UPDATE assignments SET setup_step = 'variant' WHERE id = :aid"), {"aid": aid})
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(text("UPDATE checklist_lines SET workout_type = 'unknown'"))
        await session.execute(text("UPDATE checklist_lines SET workout_type = 'strength'"))
    assert await _diff(database_url) == []

    with pytest.raises(DBAPIError, match="0018 downgrade requires"):
        await asyncio.to_thread(command.downgrade, cfg, "0017")
    async with session_factory.begin() as session:
        await session.execute(text("""
            UPDATE assignments SET setup_step = 'done', status = 'active', level_snapshot = '{"composition_version": 1}'
            WHERE id = :aid
        """), {"aid": aid})
    with pytest.raises(DBAPIError, match="0018 downgrade requires"):
        await asyncio.to_thread(command.downgrade, cfg, "0017")
    async with session_factory.begin() as session:
        await session.execute(text("UPDATE assignments SET status = 'closed' WHERE id = :aid"), {"aid": aid})
    await asyncio.to_thread(command.downgrade, cfg, "0017")
    try:
        async with session_factory() as session:
            assert await session.scalar(text("SELECT answer FROM checklist_lines WHERE checklist_id = :cid"),
                                        {"cid": cid}) == "done"
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_diary_backfill_resumes_after_committed_batch_and_interrupted_batch(engine):
    migration = import_module("natrium.migrations.versions.0012_diary_items")
    ids = sorted(uuid4() for _ in range(3))
    async with engine.begin() as conn:
        user_id = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (101) RETURNING id"))
        await conn.execute(text("ALTER TABLE diary_entries ALTER COLUMN report_date DROP NOT NULL"))
        insert_legacy = text(
            "INSERT INTO diary_entries (user_id, id, data) VALUES (:user_id, :id, :data)"
        ).bindparams(bindparam("data", type_=JSONB))
        await conn.execute(insert_legacy, [
            {"user_id": user_id, "id": entry_id, "data": {
                "id": str(entry_id), "date": "2026-11-09", "meal": "Обед", "name": "Вода", "grams": 37.5,
                "per100": {"kcal": 0, "protein": 0, "fat": 0, "carbs": 0},
            }}
            for entry_id in ids
        ])
    async with engine.begin() as conn:
        assert await conn.run_sync(migration.backfill_batch, 1) == 1
        first_id = await conn.scalar(select(DiaryEntryItem.id))
    async with engine.connect() as conn:
        async with conn.begin() as transaction:
            assert await conn.run_sync(migration.backfill_batch, 1) == 1
            await transaction.rollback()

    async with engine.begin() as conn:
        assert (await conn.execute(select(DiaryEntryItem.id))).scalars().all() == [first_id]
        assert await conn.run_sync(migration.backfill_batch, 1) == 1
        assert await conn.run_sync(migration.backfill_batch, 1) == 1
        assert await conn.run_sync(migration.backfill_batch, 1) == 0
        await conn.run_sync(migration.verify)
        parts = (await conn.execute(select(DiaryEntryItem.entry_id, DiaryEntryItem.id)
                                    .order_by(DiaryEntryItem.entry_id))).all()
        assert [part.entry_id for part in parts] == ids
        assert parts[0].id == first_id
        assert len({part.id for part in parts}) == 3
        await conn.execute(text("ALTER TABLE diary_entries ALTER COLUMN report_date SET NOT NULL"))

        await conn.execute(text("UPDATE diary_entry_items SET grams = 38 WHERE id = :id"), {"id": first_id})
        with pytest.raises(RuntimeError, match=r"2026-11-09.*расхождений 1"):
            await conn.run_sync(migration.verify)
        await conn.execute(text("UPDATE diary_entry_items SET grams = 37.5 WHERE id = :id"), {"id": first_id})
        await conn.run_sync(migration.verify)


async def test_0022_preserves_points_and_blocks_downgrade_after_purchase(database_url, engine):
    cfg = alembic_config(database_url)
    await asyncio.to_thread(command.downgrade, cfg, "0021")
    uid = None
    try:
        async with engine.begin() as conn:
            uid = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (33222) RETURNING id"))
            await conn.execute(text("INSERT INTO user_rewards (user_id, points) VALUES (:uid, 500)"), {"uid": uid})
            await conn.execute(text(
                "INSERT INTO points_ledger (user_id, event_key, reason, points, created_at) "
                "VALUES (:uid, 'test:earned:0022', 'challenge', 500, now())"
            ), {"uid": uid})
        await asyncio.to_thread(command.upgrade, cfg, "0022")
        async with engine.begin() as conn:
            row = (await conn.execute(text(
                "SELECT points, spent_points FROM user_rewards WHERE user_id = :uid"
            ), {"uid": uid})).one()
            assert tuple(row) == (500, 0)
            await conn.execute(text(
                "INSERT INTO points_ledger (user_id, event_key, reason, points, created_at) "
                "VALUES (:uid, 'test:purchase:0022', 'freeze_purchase', -200, now())"
            ), {"uid": uid})
            await conn.execute(text(
                "UPDATE user_rewards SET points = 300, spent_points = 200, freezes = 2 WHERE user_id = :uid"
            ), {"uid": uid})
        with pytest.raises(Exception, match="unused freeze purchase ledger"):
            await asyncio.to_thread(command.downgrade, cfg, "0021")
        async with engine.begin() as conn:
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == "0022"
            assert await conn.scalar(text(
                "SELECT sum(points) FROM points_ledger WHERE user_id = :uid"
            ), {"uid": uid}) == 300
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        if uid is not None:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM telegram_users WHERE id = :uid"), {"uid": uid})


async def test_0029_blocks_downgrade_with_demo_adjustments(database_url, engine):
    cfg = alembic_config(database_url)
    async with engine.begin() as conn:
        uid = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (33229) RETURNING id"))
        await conn.execute(text(
            "INSERT INTO points_ledger (user_id, event_key, reason, points, created_at) "
            "VALUES (:uid, 'test:demo:0029', 'demo_adjust', 500, now())"
        ), {"uid": uid})
    try:
        with pytest.raises(Exception, match="without demo adjustments"):
            await asyncio.to_thread(command.downgrade, cfg, "0028")
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM points_ledger WHERE user_id = :uid"), {"uid": uid})
        await asyncio.to_thread(command.downgrade, cfg, "0028")
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_0023_preserves_legacy_challenge_text_and_excludes_old_positions(database_url, engine):
    cfg = alembic_config(database_url)
    await asyncio.to_thread(command.downgrade, cfg, "0022")
    uid = None
    try:
        async with engine.begin() as conn:
            uid = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (33223) RETURNING id"))
            # отметка в живой базе невозможна без загруженного каталога направлений
            await conn.execute(text(
                "INSERT INTO directions (code, title, emoji, position) VALUES ('nutrition', 'Питание', '🥦', 1)"))
            await conn.execute(text("""
                INSERT INTO mini_challenges (key, position, text)
                VALUES ('legacy-test', 8, 'Старый изменённый текст')
            """))
            await conn.execute(text("""
                INSERT INTO program_weeks (user_id, program_week, stage, first_report_date, last_report_date,
                    days, completed_days, challenge_position, summary, closed_at)
                VALUES (:uid, 7, 2, '2026-11-01', '2026-11-07', 7, 7, 8,
                    :summary, now())
            """).bindparams(bindparam("summary", type_=JSONB)), {
                "uid": uid, "summary": {"challenge": {"week": 8, "position": 8, "text": "Уже отправленный текст"}}
            })
            await conn.execute(text("""
                INSERT INTO challenge_completions (user_id, program_week, challenge_position, completed_at)
                VALUES (:uid, 8, 8, now())
            """), {"uid": uid})
        await asyncio.to_thread(command.upgrade, cfg, "0023")
        async with engine.connect() as conn:
            row = (await conn.execute(text("""
                SELECT program_week, challenge_position, text, legacy FROM challenge_selections
                WHERE user_id = :uid
            """), {"uid": uid})).one()
            assert tuple(row) == (8, 8, "Уже отправленный текст", True)
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
        if uid is not None:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM telegram_users WHERE id = :uid"), {"uid": uid})


async def test_0032_moves_challenges_to_levels_and_keeps_marks(database_url, engine, session_factory, clock):
    cfg = alembic_config(database_url)
    async with session_factory() as session:
        await seed_catalog(session)
        await session.commit()
    await asyncio.to_thread(command.downgrade, cfg, "0031")
    try:
        async with engine.begin() as conn:
            uid = await conn.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (33232) RETURNING id"))
            await conn.execute(text("""
                INSERT INTO mini_challenges (key, position, text, seed_snapshot) VALUES
                ('challenge.01', 1, 'Правка админа', '{"position": 1, "text": "Заводской текст"}'),
                ('challenge.vegetable_variety', 2, 'Разные овощи', '{"position": 2, "text": "Разные овощи"}'),
                ('challenge.flavored_water', 9, 'Вода', '{"position": 9, "text": "Вода"}')
            """))
            await conn.execute(text("""
                INSERT INTO challenge_selections (user_id, program_week, challenge_position, text)
                VALUES (:uid, 1, 1, 'Выданный текст')
            """), {"uid": uid})
            await conn.execute(text("""
                INSERT INTO challenge_completions (user_id, program_week, challenge_position, completed_at)
                VALUES (:uid, 1, 1, now()), (:uid, 2, 2, now())
            """), {"uid": uid})
            await conn.execute(text("""
                INSERT INTO points_ledger (user_id, event_key, reason, points, program_week, created_at) VALUES
                (:uid, 'pts:challenge:' || CAST(:uid AS bigint) || chr(58) || '1', 'challenge', 50, 1, now()),
                (:uid, 'pts:challenge:' || CAST(:uid AS bigint) || chr(58) || '2', 'challenge', 50, 2, now())
            """), {"uid": uid})
            await conn.execute(text("INSERT INTO bot_texts (key, body, description) "
                                    "VALUES ('app.home.diary_open', 'x', 'x') ON CONFLICT DO NOTHING"))

        for round_number in (1, 2):
            await asyncio.to_thread(command.upgrade, cfg, "0032")
            async with engine.connect() as conn:
                marks = (await conn.execute(text(
                    "SELECT program_week, direction_code, text, points FROM challenge_completions "
                    "WHERE user_id = :uid ORDER BY program_week"), {"uid": uid})).all()
                assert [tuple(row) for row in marks] == [
                    (1, "nutrition", "Выданный текст", 50), (2, "nutrition", "Разные овощи", 50)]
                keys = (await conn.scalars(text(
                    "SELECT event_key FROM points_ledger WHERE user_id = :uid ORDER BY program_week"),
                    {"uid": uid})).all()
                assert keys == [f"pts:challenge:{uid}:{week}:nutrition" for week in (1, 2)]
                assert await conn.scalar(text(
                    "SELECT count(*) FROM bot_texts WHERE key = 'app.home.diary_open'")) == 0
                if round_number == 1:
                    rows = (await conn.execute(text("""
                        SELECT l.key, c.week, c.text, c.seed_snapshot->>'text' FROM level_challenges c
                        JOIN levels l ON l.id = c.level_id
                        WHERE l.key IN ('nutrition.vegetables', 'nutrition.water') ORDER BY l.key, c.week
                    """))).all()
                    assert [tuple(row) for row in rows] == [
                        ("nutrition.vegetables", 1, "Правка админа", "Заводской текст"),
                        ("nutrition.vegetables", 2, "Разные овощи", "Разные овощи"),
                        ("nutrition.water", 1, "Вода", "Вода"),
                        ("nutrition.water", 2, None, None),
                    ]
            if round_number == 1:
                await asyncio.to_thread(command.upgrade, cfg, "head")  # пересборка идёт по нынешним моделям
                async with session_factory() as session:
                    await rebuild_rewards(session, uid, clock.now())
                    await session.commit()
                    total = await session.scalar(text(
                        "SELECT sum(points) FROM points_ledger WHERE user_id = :uid AND reason = 'challenge'"
                    ), {"uid": uid})
                    assert total == 100  # досчёт не начислил второй раз
                await asyncio.to_thread(command.downgrade, cfg, "0031")
                async with engine.connect() as conn:
                    old = (await conn.scalars(text(
                        "SELECT event_key FROM points_ledger WHERE user_id = :uid ORDER BY program_week"),
                        {"uid": uid})).all()
                    assert old == [f"pts:challenge:{uid}:{week}" for week in (1, 2)]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_0036_adds_backup_time_and_keeps_service_state(database_url, engine):
    cfg = alembic_config(database_url)
    await asyncio.to_thread(command.downgrade, cfg, "0035")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO service_state (id, last_ok_at) VALUES (1, now())"))
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT last_ok_at, last_backup_at FROM service_state"))).one()
    assert row.last_ok_at is not None and row.last_backup_at is None
    assert await _diff(database_url) == []
