from datetime import timedelta

import pytest
from sqlalchemy import select

from natrium.bot import keyboards as kb
from natrium.bot.menu_screens import compact_snapshot_text
from natrium.models import Assignment, Checklist, ChecklistLine, DirectionWeek, Level
from natrium.services.admin_queries import student_card_data
from natrium.services.path import assignment_basis
from natrium.services.schedule import MORNING
from natrium.services.stats import user_stats
from tests.factories import create_user
from tests.test_admin_web import app, client, login  # noqa: F401
from tests.factories import authorization, habit_client, open_page


async def add_day(
    session, assignment, now, index, *, answer, required=True, delivered=True, closed=True, workout_type=None,
):
    report_date = now.date() + timedelta(days=index)
    checklist = Checklist(
        user_id=assignment.user_id, report_date=report_date, mode=MORNING, timezone="Europe/Moscow",
        scheduled_for=now, deadline_at=now, program_day_index=index + 1, program_week=index // 7 + 1,
        week_day=index % 7 + 1, chat_id=777, sent_at=now if delivered else None,
        closed_at=now if closed else None, completed_at=now if answer in ("done", "not_today", "postponed") else None,
    )
    session.add(checklist)
    await session.flush()
    session.add(ChecklistLine(
        checklist_id=checklist.id, assignment_id=assignment.id, direction_code=assignment.direction_code,
        position=1, kind="weekly_planned" if required else "weekly_offplan", required=required,
        text="Снимок отметки", answer=answer, workout_type=workout_type,
        postponed_to=report_date + timedelta(days=1) if answer == "postponed" else None,
    ))


async def test_habit_stats_windows_and_denominators_match_admin_and_mini_app(world, client, tmp_path, monkeypatch):
    uid = await create_user(world, levels={"activity.strength_mini": {"days": [5]}})
    async with world.session_factory() as s:
        assignment = await s.scalar(select(Assignment).where(Assignment.user_id == uid))
        for i in range(33):
            await add_day(
                s, assignment, world.clock.now(), i, required=i != 29, delivered=i != 30, closed=i != 32,
                answer="postponed" if i == 28 else "done" if i % 2 == 0 else "missed",
            )
        await s.commit()
        stats = await user_stats(s, uid, world.clock.now())
        admin = await student_card_data(s, uid, world.clock.now())

    assert admin.stats == stats
    assert [(w.size, w.closed_days, w.valid_days, w.filled_days) for w in stats.windows] == [
        (7, 7, 5, 2), (28, 28, 26, 13), (30, 30, 28, 14),
    ]
    for window, done, opportunities in zip(stats.windows, (1, 12, 13), (4, 25, 27)):
        activity = next(d for d in window.directions if d.code == "activity")
        assert (activity.done, activity.opportunities) == (done, opportunities)

    async with habit_client(world, tmp_path, monkeypatch) as mini:
        stats_view = await open_page(mini, authorization(777, world.clock.now()), "stats")
    cards = {card["title"]: card.get("metrics", []) for card in stats_view["cards"]}
    await login(client)
    page = (await client.get(f"/users/{uid}/profile?section=weeks")).text
    for window in stats.windows:
        expected = f"{window.fill_percent}% · {window.filled_days} / {window.valid_days}"
        assert {"label": "Заполнение", "value": expected} in cards[f"Последние {window.size} закрытых дней"]
        assert (f"<h3>{window.size} дней</h3>" in page) == (window.size != 30)  # в профиле админки — только 7 и 28
        if window.size == 30:
            continue
        assert f"<b>{window.fill_percent}%</b>" in page and f"<small>{window.filled_days} из {window.valid_days}</small>" in page
    assert "Перенос убирает строку из исходного дня" in page
    assert "Внеплановая строка входит только" in page
    assert "нет данных" in page


async def test_habit_stats_keep_done_and_weekly_credit_distinct_and_show_snapshots(world, client, tmp_path, monkeypatch):
    uid = await create_user(world, levels={"activity.strength_twice": {"days": [0, 2]}})
    now = world.clock.now()
    async with world.session_factory() as s:
        activity = await s.scalar(select(Assignment).where(Assignment.user_id == uid))
        # Историческое назначение с условиями старой версии программы.
        activity.level_snapshot = {
            **activity.level_snapshot, "key": "activity.three_activities",
            "title": "3 активности в неделю", "position": 6,
            "task_text": "3 активности в неделю: 2 силовые + 1 новая или любимая (бассейн, велосипед, танцы, игра)",
            "checklist_template": "Активность: силовая или новая/любимая",
            "composition_version": 1, "min_start_per_week": None,
            "rules": {
                "composition": [
                    {"kind": "strength", "count": 2, "label": "Силовая"},
                    {"kind": "other", "count": 1, "label": "Новая или любимая активность"},
                ],
            },
            "target_per_week": 3, "plan_b_text": "2 активности", "plan_b_target_per_week": 2,
        }
        activity.target_per_week = activity.personal_per_week = 3
        activity.planned_weekdays = [0, 2, 4]
        # Снимок выбранного задания подаётся через тот же контракт, что и выбор варианта.
        sleep = await s.scalar(select(Level).where(Level.key == "sleep.morning_daylight"))
        s.add(Assignment(
            user_id=uid, direction_code="sleep", level_id=sleep.id, status="active", accelerated=True,
            level_snapshot={
                "key": "sleep.caffeine_cutoff", "title": "Выбранный вариант <сна>", "variant_key": "synthetic",
                "task_text": "Кофеин за 8 часов до сна", "checklist_template": "Кофеин за 8 часов до сна",
                "target_per_week": 6, "report_scope": "day", "cadence": "daily",
            },
        ))
        sleep.title = "Редакция каталога после назначения"
        for index, kind in enumerate(("strength", "strength", "other", "other")):
            await add_day(s, activity, now, index, answer="done", workout_type=kind)
        await add_day(s, activity, now, 7, answer="done", workout_type="other", closed=False)
        await add_day(s, activity, now, 8, answer="done", workout_type="other", closed=False)
        for program_week in (1, 2):
            s.add(DirectionWeek(
                user_id=uid, assignment_id=activity.id, direction_code="activity", program_week=program_week,
                level_key=activity.level_snapshot["key"], level_position=6, per_week=3, target=3, opened_at=now,
                # Сохранённый итог первой недели намеренно отличается от пересчёта по строкам.
                done=2 if program_week == 1 else None, success=False if program_week == 1 else None,
                closed_at=now if program_week == 1 else None,
            ))
        activity.plan_b = True  # Уже выданная вторая неделя остаётся на условиях полной цели.
        await s.commit()
        card = await student_card_data(s, uid, now)

    summary = next(d for d in card.stats.w30.directions if d.code == "activity")
    assert (summary.done, summary.opportunities) == (4, 4)
    current, history = card.weekly_results
    live_activity = next(c for c in current.cells if c and c.direction_code == "activity")
    past_activity = next(c for c in history.cells if c and c.direction_code == "activity")
    assert (live_activity.done, live_activity.per_week, live_activity.plan_b) == (1, 3, False)
    assert live_activity.basis.requires_composition
    assert (past_activity.done, past_activity.success) == (2, False)

    async with habit_client(world, tmp_path, monkeypatch) as mini:
        task_view = await open_page(mini, authorization(777, world.clock.now()), "tasks")
    assert "Выбранный вариант <сна>" in str(task_view)
    assert "Редакция каталога" not in str(task_view)
    assert any({"label": "Зачтено за неделю", "value": "1 / 3"} in card.get("metrics", [])
               for card in task_view["cards"])

    await login(client)
    page = "".join([
        (await client.get(f"/users/{uid}/profile?section={section}")).text for section in ("weeks", "tasks", "checklists")
    ])
    assert "<b>1 из 3</b>" in page and "<b>2 из 3</b>" in page
    assert "Снимок отметки" in page and "Силовая" in page and "Новая или любимая активность" in page
    assert "Другой вариант задания" in page and "Выбранный вариант &lt;сна&gt;" in page
    assert "Редакция каталога" not in page


async def test_legacy_progress_callbacks_open_corresponding_mini_app_section(world):
    from urllib.parse import parse_qs, urlsplit

    await create_user(world)
    for callback, expected in ((kb.CB_PATH_BASIS, "path"), ("ss:basis", "stats"), ("ss:cal:2026-12", "stats")):
        await world.press(callback)
        link = world.sends()[-1].reply_markup.inline_keyboard[0][0].web_app.url
        assert parse_qs(urlsplit(link).query)["page"] == [expected]


@pytest.mark.parametrize(
    ("version", "personal", "plan_b", "typed", "composition"),
    [
        (None, None, False, False, False),
        (1, None, False, True, True),
        (1, 2, False, True, False),
        (1, None, True, True, False),
    ],
)
def test_habit_stats_show_composition_only_for_versioned_full_goal(version, personal, plan_b, typed, composition):
    snapshot = {"key": "activity.three_activities", "target_per_week": 3, "plan_b_target_per_week": 2}
    if version is not None:
        snapshot["composition_version"] = version
    assignment = Assignment(
        direction_code="activity", level_snapshot=snapshot, target_per_week=3, personal_per_week=personal,
        plan_b=plan_b, accelerated=False,
    )
    basis = assignment_basis(assignment)
    assert basis.typed is typed and basis.requires_composition is composition
    assert (basis.target, basis.per_week) == (3, personal or (2 if plan_b else 3))


@pytest.mark.parametrize("key", ["sleep.morning_daylight", "sleep.caffeine_cutoff"])
def test_habit_stats_explain_day_scope_from_snapshot(key):
    assignment = Assignment(direction_code="sleep", level_snapshot={
        "key": key, "report_scope": "day", "target_per_week": 5,
    })
    assert assignment_basis(assignment).report_scope_text == "Отметка за отчётный день."


def test_habit_stats_bound_snapshot_text_without_splitting_html_entities():
    text = compact_snapshot_text("<☀️&🌙" * 100, 12)
    assert text == "&lt;☀️&amp;…"
    assert len(text.encode("utf-16-le")) // 2 <= 12
