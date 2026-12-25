"""Правка уровня доходит до учеников: показ — сразу, условия — с новой программной недели."""

from datetime import time, timedelta

import pytest
from sqlalchemy import select, update

from natrium.models import Assignment, Level, PointsLedger, ProgressOffer
from natrium.services import assignments as asg, progression as prog
from natrium.services.catalog import seed_catalog
from natrium.services.catalog_admin import set_level_active
from natrium.services.level_variants import VARIANT_OPTIONS
from natrium.services.schedule import MORNING
from tests.factories import assignments_of, create_user, db_all, slot_of
from tests.test_admin_catalog import edit_level, get_level
from tests.test_level_variants import alternative
from tests.test_progression import START, answer, dws, offers, one_dw, play, setup

VEG = "nutrition.vegetables"  # ежедневный: цель 6, старт от 3


async def only(world, uid, direction="nutrition", status="active") -> Assignment:
    (a,) = await assignments_of(world, uid, status, direction=direction)
    return a


async def set_snapshot(world, assignment_id: int, **changes) -> None:
    async with world.session_factory.begin() as s:
        a = await s.get(Assignment, assignment_id)
        a.level_snapshot = {**a.level_snapshot, **changes}


async def issue_week(world, uid: int, week: int) -> None:
    """Условия недели фиксируются так же, как при выдаче её первого чек-листа."""
    async with world.session_factory.begin() as s:
        await prog.lock_profile(s, uid)
        await prog.prepare_week(s, uid, week, world.clock.now())


async def new_setup(world, level_key: str, telegram_id: int = 888) -> Assignment:
    uid = await create_user(world, levels={}, telegram_id=telegram_id)
    async with world.session_factory.begin() as s:
        level = await s.scalar(select(Level).where(Level.key == level_key))
        return await asg.create_setup_assignment(s, uid, level)


async def reload(world, assignment_id: int) -> Assignment:
    (a,) = await db_all(world, Assignment, Assignment.id == assignment_id)
    return a


# --- показ -------------------------------------------------------------------------------------------------------

async def test_display_reaches_active_setup_and_closed_at_once(world):
    uid = await setup(world, {VEG: {}})
    closed_uid = await setup(world, {VEG: {}}, telegram_id=778)
    closed = await only(world, closed_uid)
    async with world.session_factory.begin() as s:
        await s.execute(update(Assignment).where(Assignment.id == closed.id).values(status="closed"))
    pending = await new_setup(world, VEG)

    result = await edit_level(world, VEG, title="Новое имя", why_text="Новое зачем", difficulty="4",
                              target_per_week="5")
    assert (result.assignments_updated, result.terms_next_week) == (2, 1)
    for assignment_id in ((await only(world, uid)).id, pending.id, closed.id):
        snap = (await reload(world, assignment_id)).level_snapshot
        assert (snap["title"], snap["why_text"], snap["difficulty"]) == ("Новое имя", "Новое зачем", 4)
    # условия: активное и пройденное прежние, нетронутая настройка пересобрана
    assert (await only(world, uid)).level_snapshot["target_per_week"] == 6
    assert (await reload(world, closed.id)).level_snapshot["target_per_week"] == 6
    fresh = await reload(world, pending.id)
    assert fresh.level_snapshot["target_per_week"] == 5 and fresh.target_per_week == 5
    assert fresh.personal_per_week is None and fresh.setup_step == "frequency"


async def test_started_setup_is_not_reset(world):
    pending = await new_setup(world, VEG)
    async with world.session_factory.begin() as s:
        a = await asg.get_owned_setup(s, pending.user_id, pending.id)
        await asg.choose_frequency(s, a, 4)
    await edit_level(world, VEG, title="Новое имя", target_per_week="5")
    a = await reload(world, pending.id)
    assert (a.setup_step, a.personal_per_week, a.target_per_week) == ("days", 4, 6)
    assert a.level_snapshot["title"] == "Новое имя" and a.level_snapshot["target_per_week"] == 6


async def test_variant_branches_follow_their_source(world):
    key = "activity.walk_60"
    await edit_level(world, key, **alternative())
    unchosen = await new_setup(world, key, 801)
    main = await new_setup(world, key, 802)
    branch = await new_setup(world, key, 803)
    async with world.session_factory.begin() as s:
        for pending, choice in ((main, "main"), (branch, "alternative")):
            a = await asg.get_owned_setup(s, pending.user_id, pending.id)
            await asg.choose_variant(s, a, choice)

    result = await edit_level(world, key, title="Основной новый", **alternative("Замена новая"))
    assert result.assignments_updated == 3
    options = (await reload(world, unchosen.id)).level_snapshot[VARIANT_OPTIONS]
    assert (options["main"]["title"], options["alternative"]["title"]) == ("Основной новый", "Замена новая")
    assert (await reload(world, main.id)).level_snapshot["title"] == "Основной новый"
    assert (await reload(world, branch.id)).level_snapshot["title"] == "Замена новая"

    # альтернативу убрали: выбравшему её ничего не меняем, невыбранная карточка пересобирается без выбора
    before = (await reload(world, branch.id)).level_snapshot
    await edit_level(world, key, title="Ещё раз", alt_enabled="0")
    assert (await reload(world, branch.id)).level_snapshot == before
    assert (await reload(world, main.id)).level_snapshot["title"] == "Ещё раз"
    rebuilt = await reload(world, unchosen.id)
    assert VARIANT_OPTIONS not in rebuilt.level_snapshot and rebuilt.setup_step == "frequency"


async def test_other_composition_version_is_left_alone(world):
    uid = await setup(world, {VEG: {}})
    a = await only(world, uid)
    await set_snapshot(world, a.id, composition_version=1)
    before = (await only(world, uid)).level_snapshot
    result = await edit_level(world, VEG, title="Новое имя", target_per_week="5")
    await issue_week(world, uid, 1)
    assert (result.assignments_updated, result.terms_next_week) == (0, 0)
    assert (await only(world, uid)).level_snapshot == before


async def test_prep_and_plan_b_do_not_appear_or_disappear(world):
    uid = await setup(world, {VEG: {}})
    a = await only(world, uid)
    await set_snapshot(world, a.id, prep_step_text=None)
    await edit_level(world, VEG, prep_step_text="Новый шаг")
    assert (await only(world, uid)).level_snapshot["prep_step_text"] is None
    await set_snapshot(world, a.id, prep_step_text="Старый шаг")
    await edit_level(world, VEG, prep_step_text="", title="Без шага")
    assert (await only(world, uid)).level_snapshot["prep_step_text"] == "Старый шаг"
    assert (await only(world, uid)).level_snapshot["plan_b_text"]


async def test_seed_repairs_drift_and_is_idempotent(world):
    uid = await setup(world, {VEG: {}})
    a = await only(world, uid)
    level = await get_level(world, VEG)
    await set_snapshot(world, a.id, title="Старое имя", why_text="Старое зачем")

    async with world.session_factory.begin() as s:
        first = await seed_catalog(s)
    assert first.assignments_updated == 1 and "обновлено заданий учеников: 1" in first.summary()
    snap = (await only(world, uid)).level_snapshot
    assert (snap["title"], snap["why_text"]) == (level.title, level.why_text)

    async with world.session_factory.begin() as s:
        second = await seed_catalog(s)
    assert second.assignments_updated == 0 and second.summary() == "изменений нет"
    assert (await only(world, uid)).level_snapshot == snap


async def test_removed_level_is_not_synced(world):
    uid = await setup(world, {VEG: {}})
    level = await get_level(world, VEG)
    async with world.session_factory.begin() as s:
        await set_level_active(s, level.id, "nutrition", level.updated_at, active=False)
    before = (await only(world, uid)).level_snapshot
    async with world.session_factory.begin() as s:
        await s.execute(update(Level).where(Level.id == level.id).values(title="Снятый", target_per_week=5))
    async with world.session_factory.begin() as s:
        report = await seed_catalog(s)
    await issue_week(world, uid, 1)
    assert report.assignments_updated == 0
    assert (await only(world, uid)).level_snapshot == before


# --- условия -----------------------------------------------------------------------------------------------------

async def test_new_target_starts_from_next_week(world):
    await edit_level(world, VEG, target_per_week="5")
    uid = await setup(world, {VEG: {}})
    await world.tick(slot_of(START, MORNING, time(8, 30)))
    points = [(p.id, p.amount) for p in await db_all(world, PointsLedger)]
    result = await edit_level(world, VEG, target_per_week="7")
    assert result.terms_next_week == 1
    # повторная выдача внутри недели ничего не меняет
    await issue_week(world, uid, 1)
    async with world.session_factory.begin() as s:
        await prog.apply_now(s, uid, world.clock.now(), directions=["nutrition"])
    a = await only(world, uid)
    assert (a.target_per_week, a.personal_per_week, a.level_snapshot["target_per_week"]) == (5, 5, 5)
    row = await one_dw(world, uid, 1, "nutrition")
    assert (row.per_week, row.target) == (5, 5)
    assert [(p.id, p.amount) for p in await db_all(world, PointsLedger)] == points

    await play(world, uid, 1, {})
    await play(world, uid, 2, {}, close=False)
    a = await only(world, uid)
    assert (a.target_per_week, a.personal_per_week) == (7, 7)
    row = await one_dw(world, uid, 2, "nutrition")
    assert (row.per_week, row.target) == (7, 7)
    assert (await one_dw(world, uid, 1, "nutrition")).per_week == 5


@pytest.mark.parametrize("frequency,edit,expected", [
    (4, {"target_per_week": "7"}, (7, 4)),
    (3, {"min_start_per_week": "5"}, (6, 5)),
    (5, {"target_per_week": "4", "min_start_per_week": "2"}, (4, 4)),
    (3, {"min_start_per_week": ""}, (6, 6)),
])
async def test_reduced_frequency_stays_inside_new_bounds(world, frequency, edit, expected):
    uid = await setup(world, {VEG: {"frequency": frequency}})
    a = await only(world, uid)
    days = a.planned_weekdays
    await edit_level(world, VEG, **edit)
    await issue_week(world, uid, 1)
    a = await only(world, uid)
    assert (a.target_per_week, a.personal_per_week) == expected
    assert a.planned_weekdays == days and not a.plan_b


async def test_pending_frequency_is_brought_into_bounds(world):
    uid = await setup(world, {VEG: {"frequency": 4}})
    a = await only(world, uid)
    async with world.session_factory.begin() as s:
        await s.execute(update(Assignment).where(Assignment.id == a.id)
                        .values(pending_terms={"personal_per_week": 3, "from_week": 9}))
    await edit_level(world, VEG, min_start_per_week="5")
    await issue_week(world, uid, 1)
    a = await only(world, uid)
    assert a.pending_terms == {"personal_per_week": 5, "from_week": 9}


@pytest.mark.parametrize("new_choices,expected", [("1, 2", 2), ("1, 3", 1), ("3, 4", 3)])
async def test_target_choices_keep_or_move_to_nearest(world, new_choices, expected):
    key = "nutrition.meal_prep"
    await edit_level(world, key, target_choices="1, 2", target_per_week="1", min_start_per_week="")
    uid = await setup(world, {key: {"frequency": 2, "days": [1, 4]}})
    await edit_level(world, key, target_choices=new_choices, target_per_week=new_choices[0],
                     plan_b_target_per_week="1")
    await issue_week(world, uid, 1)
    a = await only(world, uid)
    assert (a.target_per_week, a.personal_per_week) == (expected, expected)


async def test_missing_required_param_keeps_params_rules_and_template(world):
    uid = await setup(world, {VEG: {}})
    before = (await only(world, uid)).level_snapshot
    async with world.session_factory.begin() as s:
        await s.execute(update(Level).where(Level.key == VEG).values(
            required_params=[{"key": "bedtime", "required": True}], rules={"wake_window_minutes": 1}))
    await edit_level(world, VEG, checklist_template="Отбой в {bedtime}", target_per_week="7")
    assert (await only(world, uid)).level_snapshot["checklist_template"] == before["checklist_template"]
    await issue_week(world, uid, 1)
    snap = (await only(world, uid)).level_snapshot
    assert snap["target_per_week"] == 7
    for field in ("required_params", "rules", "checklist_template"):
        assert snap[field] == before[field]


async def test_week_closed_after_next_one_was_issued(world):
    uid = await setup(world, {VEG: {"frequency": 3}})
    await play(world, uid, 1, {"nutrition": 3})
    issued = await play(world, uid, 2, {"nutrition": 3}, close=False)
    await edit_level(world, VEG, target_per_week="4")
    await issue_week(world, uid, 3)
    assert (await only(world, uid)).target_per_week == 4
    await world.tick(issued[-1].deadline_at)

    row = await one_dw(world, uid, 2, "nutrition")
    assert (row.per_week, row.target, row.success, row.outcome) == (3, 6, True, "raise_frequency")
    (offer,) = await offers(world, uid, "raise_frequency")
    assert offer.options == ["f:4", "stay"]


async def test_raise_offer_without_valid_option_is_not_created(world):
    uid = await setup(world, {VEG: {"frequency": 3}})
    await play(world, uid, 1, {"nutrition": 3})
    issued = await play(world, uid, 2, {"nutrition": 3}, close=False)
    await edit_level(world, VEG, target_per_week="3")
    await issue_week(world, uid, 3)
    await world.tick(issued[-1].deadline_at)
    assert await offers(world, uid, "raise_frequency") == []


async def test_open_offer_expires_and_stale_answer_is_rejected(world):
    uid = await setup(world, {VEG: {"frequency": 3}})
    await play(world, uid, 1, {"nutrition": 3})
    await play(world, uid, 2, {"nutrition": 3})
    (offer,) = await offers(world, uid, "raise_frequency", status="open")
    assert "f:4" in offer.options
    await edit_level(world, VEG, min_start_per_week="5")
    # неделя ещё не выдана: предложение открыто, после выдачи — истекает
    assert (await offers(world, uid, "raise_frequency"))[0].status == "open"
    world.clock.set(world.clock.now() + timedelta(minutes=1))
    await issue_week(world, uid, 3)
    assert (await offers(world, uid, "raise_frequency"))[0].status == "expired"
    assert (await answer(world, uid, offer.id, "f:4")).status == "expired"

    async with world.session_factory.begin() as s:
        await s.execute(update(ProgressOffer).where(ProgressOffer.id == offer.id).values(status="open"))
    assert (await answer(world, uid, offer.id, "f:4")).status == "expired"
    assert (await only(world, uid)).personal_per_week == 5
    assert all(row.per_week == 3 for row in await dws(world, uid) if row.program_week < 3)
