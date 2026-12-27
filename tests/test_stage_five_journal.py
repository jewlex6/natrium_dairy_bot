from natrium.models import Assignment, ProgramWeek, Survey, UserAchievement
from natrium.services.progression_rules import STAGE_END_WEEKS, stage_bounds, stage_of
from tests.factories import db_all, events_of, msk, outbox_of
from tests.telegram import command_update, tg_user
from tests.test_food_journal import at
from tests.test_habit_api import authorization, habit_client, screen_get  # noqa: F401
from tests.test_progression import play, setup


def test_fifth_stage_boundaries():
    assert [stage_bounds(stage) for stage in range(1, 6)] == [(1, 4), (5, 8), (9, 12), (13, 16), (17, 18)]
    assert STAGE_END_WEEKS == (4, 8, 12, 16, 18)
    assert [stage_of(w) for w in (16, 17, 18, 19, 20, 24)] == [4, 5, 5, 5, 5, 5]


async def test_stage_five_only_at_week_eighteen(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    for week in range(1, 21):
        await play(world, uid, week, {"nutrition": 0})
    summaries = {w.program_week: w.summary.get("stage_summary") for w in await db_all(world, ProgramWeek)}
    assert [week for week, stage in sorted(summaries.items()) if stage] == [4, 8, 12, 16, 18]
    assert summaries[18]["weeks"] == [17, 18]
    assert summaries[18]["days"] == 14
    assert summaries[18]["name"] == "Продвинутый"
    assert len(await events_of(world, "stage_completed")) == 5
    assert len(await outbox_of(world, "stage_image")) == 5
    assert {s.stage for s in await db_all(world, Survey)} == set(range(1, 6))
    assert {a.achievement_key for a in await db_all(world, UserAchievement)} >= {f"stage_{n}" for n in range(1, 6)}


async def test_diary_prompt_in_both_interfaces_and_history_after_checkpoint(world, habit_client):  # noqa: F811
    from sqlalchemy import text as sql_text
    async with world.session_factory() as session:
        assert await session.scalar(sql_text("SELECT version_num FROM alembic_version")) == "0034"
    uid = await setup(world, {"nutrition.food_diary": {}})
    await world.tick(msk(2026, 12, 1, 8, 30))
    from natrium.bot.checklist_view import render_line
    from natrium.services.checklists import load_snapshot
    checklist = (await world.checklists(uid))[-1]
    async with world.session_factory() as session:
        snap = await load_snapshot(session, checklist.id, now=world.clock.now())
    line = next(row for row in snap.lines if row.direction_code == "nutrition")
    prompt = "Это вся еда за сегодня? Если что-то забылось, запиши хотя бы текстом"
    assert render_line(line).count(prompt) == 1
    counter = f"· {line.week_done} из {line.week_target} на неделе"
    assert render_line(line).index(counter) < render_line(line).index(prompt)
    assert render_line(line).endswith("дневник — /diary.")
    home = await screen_get(habit_client, authorization(777, world.clock.now()), page="home")
    rows = [r for card in home["cards"] if card.get("view", {}).get("type") == "checklist"
            for r in card["view"]["rows"]]
    assert sum(row["text"].count(prompt) for row in rows) == 1
    await world.dp.feed_update(world.bot, at(command_update("/food Текстовая запись", tg_user()), world.clock.now()))
    async with world.session_factory.begin() as session:
        from sqlalchemy import select
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == uid))
        assignment.status = "closed"
        assignment.close_reason = "consolidated"
        assignment.checkpoint_week = 1
    await world.command("/diary")
    assert "Текстовая запись" in world.sends()[-1].text  # пройденный уровень не закрывает дневник
