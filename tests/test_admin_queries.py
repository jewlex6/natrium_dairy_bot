"""Источники данных админки (этап 05): student_card_data и survey_overview. Совпадение с ботом, «перезапуск»."""

from datetime import timedelta

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from natrium.db import make_session_factory
from natrium.models import Survey, SurveyAnswer
from natrium.services.admin_queries import student_card_data, survey_overview
from tests.factories import create_user
from tests.test_progression import setup
from tests.test_rewards import finish, press_day
from tests.factories import authorization, habit_client, open_page


async def test_student_card_matches_mini_app_and_survives_restart(world, tmp_path, monkeypatch):
    uid = await setup(world, None)
    await press_day(world, uid, 0, "d")
    await press_day(world, uid, 1, "n")
    cl = await press_day(world, uid, 2, "d")
    await finish(world, cl)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, authorization(777, world.clock.now()), 'stats')

    engine = create_async_engine(world.settings.database_url, poolclass=NullPool)  # как после перезапуска процесса
    try:
        async with make_session_factory(engine)() as s:
            card = await student_card_data(s, uid, world.clock.now())
    finally:
        await engine.dispose()
    assert card is not None and card.user.id == uid and card.profile is not None
    st = card.stats
    cards = {item["title"]: {m["label"]: m["value"] for m in item.get("metrics", [])} for item in data["cards"]}
    assert cards["Последние 7 закрытых дней"]["Заполнение"] == f"{st.w7.fill_percent}% · {st.w7.filled_days} / {st.w7.valid_days}"
    for direction in st.w28.directions:
        expected = f"{direction.percent}% · {direction.done} / {direction.opportunities}" if direction.opportunities else "—"
        assert cards["Последние 28 закрытых дней"][direction.title] == expected
    assert cards["Прогресс"]["Очки"] == str(st.points) and st.points == card.points_total > 0
    assert card.access.is_active and len(card.access_periods) == 1
    assert (card.week, card.stage, card.stage_title) == (1, 1, "Фундамент")
    assert card.last_answer_at is not None and len(card.assignments) == 3
    assert [c.checklist.report_date for c in card.checklists] == sorted(
        (c.checklist.report_date for c in card.checklists), reverse=True)
    assert all(len(c.lines) == 3 for c in card.checklists) and len(card.checklists) == 4  # день 3 выдан при закрытии дня 2
    assert [a.achievement_key for a in card.achievements] == ["first_step"]
    assert card.points_recent and card.points_recent[0].id > card.points_recent[-1].id
    assert card.direction_weeks and {dw.direction_code for dw in card.direction_weeks} == {"nutrition", "sleep", "activity"}
    assert card.surveys == [] and card.program_weeks == [] and isinstance(card.content, list)


async def test_missing_user_and_empty_student(world):
    async with world.session_factory() as s:
        assert await student_card_data(s, 12345, world.clock.now()) is None
    uid = await create_user(world, levels={}, onboarded=False)
    async with world.session_factory() as s:
        card = await student_card_data(s, uid, world.clock.now())
    assert card is not None and card.last_answer_at is None and card.checklists == []
    assert card.stats.w7.valid_days == 0 and card.stats.points == 0 and card.week == 1


async def test_survey_overview_and_card_show_answers_from_database(world):
    first = await create_user(world, levels={}, telegram_id=777)
    second = await create_user(world, levels={}, telegram_id=888)
    now = world.clock.now()
    async with world.session_factory() as s:
        for uid, stage, answers, done in ((first, 1, {"mood": "great", "hardest": "sleep"}, False),
                                          (second, 1, {"mood": "ok", "hardest": "time", "coach": "yes",
                                                       "renew": "think"}, True),
                                          (second, 2, {"mood": "hard"}, False)):
            survey = Survey(user_id=uid, stage=stage, status="completed" if done else "open",
                            completed_at=now if done else None)
            s.add(survey)
            await s.flush()
            for key, answer in answers.items():
                s.add(SurveyAnswer(survey_id=survey.id, user_id=uid, question_key=key, answer=answer,
                                   answered_at=now))
        await s.commit()
    engine = create_async_engine(world.settings.database_url, poolclass=NullPool)
    try:
        async with make_session_factory(engine)() as s:
            rows = await survey_overview(s)
            stage1 = await survey_overview(s, stage=1)
            card = await student_card_data(s, second, now + timedelta(days=1))
    finally:
        await engine.dispose()
    assert [(r.user_id, r.stage, r.status) for r in rows] == [(first, 1, "open"), (second, 1, "completed"),
                                                              (second, 2, "open")]
    assert rows[1].answers == {"mood": "ok", "hardest": "time", "coach": "yes", "renew": "think"}
    assert rows[1].username == "anya_test" and len(stage1) == 2
    assert [(sv.survey.stage, sv.answers.get("mood")) for sv in card.surveys] == [(1, "ok"), (2, "hard")]
