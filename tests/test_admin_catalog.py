"""Админка, фаза A: редактирование каталога (уровни, материалы, челленджи, тексты бота) на уровне сервисов."""

from datetime import time, timedelta

import pytest
from sqlalchemy import select, update

from natrium.bot.menu_screens import build_tasks
from natrium.models import Assignment, BotText, ContentItem, Level, MiniChallenge
from natrium.services import assignments as asg
from natrium.services import library
from natrium.services.catalog_admin import (
    ORDER_LOCKED_MESSAGE,
    EditConflict,
    ValidationFailed,
    list_bot_texts,
    list_challenges,
    list_content,
    list_levels,
    move_level,
    update_bot_text,
    update_challenge,
    update_content,
    update_level,
)
from natrium.services.schedule import MORNING
from natrium.services.content import item_line, render_card
from natrium.services.texts import load_texts, text
from tests.factories import create_user, slot_of
from tests.test_progression import START, setup

TEXT_FIELDS = ("title", "task_text", "checklist_template", "why_text", "plan_b_text", "materials_text",
               "prep_step_text")


def form(level: Level, **over) -> dict[str, str]:
    data = {f: getattr(level, f) or "" for f in TEXT_FIELDS}
    data.update(
        target_per_week=str(level.target_per_week),
        min_start_per_week="" if level.min_start_per_week is None else str(level.min_start_per_week),
        plan_b_target_per_week="" if level.plan_b_target_per_week is None else str(level.plan_b_target_per_week),
        target_choices=", ".join(str(x) for x in level.target_choices or []),
        difficulty=str(level.difficulty),
    )
    data.update(over)
    return data


async def get_level(world, key: str) -> Level:
    async with world.session_factory() as s:
        return await s.scalar(select(Level).where(Level.key == key))


async def edit_level(world, lkey: str, expected=None, **over):
    """Один вызов update_level в своей транзакции; ошибки откатывают транзакцию."""
    level = await get_level(world, lkey)
    async with world.session_factory() as s:
        try:
            result = await update_level(s, level.id, form(level, **over), expected or level.updated_at)
            await s.commit()
            return result
        except Exception:
            await s.rollback()
            raise


async def assignment_of(world, uid: int, direction: str) -> Assignment:
    async with world.session_factory() as s:
        return await s.scalar(select(Assignment).where(Assignment.user_id == uid, Assignment.direction_code == direction,
                                                       Assignment.status == "active"))


# --- 4. тексты уровня: сразу, правила и частоты — только новым ---------------------------------------------------------

async def test_level_text_reaches_open_assignments_next_checklist_and_tasks_but_not_issued_lines(world):
    uid = await setup(world, None)
    await world.tick(slot_of(START, MORNING, time(8, 30)))  # день 1 выдан со старым текстом
    (old_cl,) = await world.checklists(uid)
    old_lines = {line.direction_code: line.text for line in await world.lines(old_cl.id)}
    # закрытое назначение сна не должно меняться
    async with world.session_factory() as s:
        await s.execute(update(Assignment).where(Assignment.user_id == uid, Assignment.direction_code == "sleep")
                        .values(status="closed"))
        await s.commit()

    result = await edit_level(world, "nutrition.vegetables", title="Овощи: новая версия",
                              task_text="Новое описание задания", checklist_template="Новая строка про овощи",
                              why_text="Новое «зачем»", plan_b_text="Новый План Б")
    assert result.changed and result.assignments_updated == 1
    level = await get_level(world, "nutrition.vegetables")
    assert level.title == "Овощи: новая версия" and level.checklist_template == "Новая строка про овощи"
    a = await assignment_of(world, uid, "nutrition")
    snap = a.level_snapshot
    assert (snap["title"], snap["task_text"], snap["checklist_template"], snap["why_text"], snap["plan_b_text"]) == (
        "Овощи: новая версия", "Новое описание задания", "Новая строка про овощи", "Новое «зачем»", "Новый План Б")
    # частоты и правила в снимке прежние
    assert snap["target_per_week"] == level.target_per_week == 6 and snap["rules"] == level.rules

    # выданная строка осталась со старым текстом, следующий чек-лист — с новым
    assert {line.direction_code: line.text for line in await world.lines(old_cl.id)} == old_lines
    await world.tick(slot_of(START + timedelta(days=1), MORNING, time(8, 30)))
    day2 = await world.checklist(uid, START + timedelta(days=1))
    nutrition = next(line for line in await world.lines(day2.id) if line.direction_code == "nutrition")
    assert "Новая строка про овощи" in nutrition.text and "Новая строка про овощи" not in old_lines["nutrition"]
    async with world.session_factory() as s:
        body, _ = await build_tasks(s, uid, world.clock.now(), world.settings)
    assert "Новое описание задания" in body and "Овощи: новая версия" in body

    # закрытое назначение не тронуто
    async with world.session_factory() as s:
        closed = await s.scalar(select(Assignment).where(Assignment.user_id == uid, Assignment.status == "closed"))
    sleep_level = await get_level(world, "sleep.wake_window_2h")
    assert closed.level_snapshot["title"] == sleep_level.title
    res = await edit_level(world, "sleep.wake_window_2h", title="Сон: новое имя")
    assert res.changed and res.assignments_updated == 0
    async with world.session_factory() as s:
        assert (await s.get(Assignment, closed.id)).level_snapshot["title"] == sleep_level.title


async def test_frequency_change_applies_only_to_new_assignments(world):
    uid = await setup(world, None)
    await edit_level(world, "nutrition.vegetables", target_per_week="5", plan_b_target_per_week="2",
                     min_start_per_week="2")
    level = await get_level(world, "nutrition.vegetables")
    assert (level.target_per_week, level.min_start_per_week, level.plan_b_target_per_week) == (5, 2, 2)
    a = await assignment_of(world, uid, "nutrition")
    assert a.level_snapshot["target_per_week"] == 6 and a.level_snapshot["min_start_per_week"] == 3
    assert a.level_snapshot["plan_b_target_per_week"] is None and asg.week_target(a) == 6
    other = await create_user(world, levels={}, telegram_id=888)
    async with world.session_factory() as s:
        fresh = await asg.create_setup_assignment(s, other, await s.get(Level, level.id))
        await s.commit()
    assert fresh.level_snapshot["target_per_week"] == 5 and fresh.level_snapshot["min_start_per_week"] == 2


async def test_prep_and_plan_b_presence_is_not_changed_for_issued_assignments(world):
    uid = await setup(world, None)
    a = await assignment_of(world, uid, "nutrition")
    assert a.level_snapshot["prep_step_text"] and a.level_snapshot["plan_b_text"]
    level = await get_level(world, "nutrition.vegetables")
    # убрали шаг у уровня — в выданном задании он остаётся, новый текст шага переносится, пока шаг был
    await edit_level(world, "nutrition.vegetables", prep_step_text="")
    assert (await get_level(world, "nutrition.vegetables")).prep_step_text is None
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot["prep_step_text"] == level.prep_step_text
    await edit_level(world, "nutrition.vegetables", prep_step_text="Новый шаг")
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot["prep_step_text"] == "Новый шаг"
    # шага не было в снимке — не появляется
    async with world.session_factory() as s:
        await s.execute(update(Assignment).where(Assignment.id == a.id).values(
            level_snapshot={**a.level_snapshot, "prep_step_text": None}))
        await s.commit()
    res = await edit_level(world, "nutrition.vegetables", prep_step_text="Ещё шаг")
    assert res.assignments_updated == 0
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot["prep_step_text"] is None


# --- 5. отклонение неверного ввода ----------------------------------------------------------------------------------

@pytest.mark.parametrize("over,field", [
    ({"target_per_week": "0"}, "target_per_week"),
    ({"target_per_week": "8"}, "target_per_week"),
    ({"target_per_week": "abc"}, "target_per_week"),
    ({"target_per_week": ""}, "target_per_week"),
    ({"min_start_per_week": "7"}, "min_start_per_week"),  # больше цели 6
    ({"min_start_per_week": "x"}, "min_start_per_week"),
    ({"plan_b_target_per_week": "9"}, "plan_b_target_per_week"),
    ({"target_choices": "1, 2", "target_per_week": ""}, "target_per_week"),  # варианты без цели
    ({"target_choices": "1, 2"}, "target_choices"),  # минимум не равен цели 6
    ({"target_choices": "6"}, "target_choices"),  # одно значение
    ({"target_choices": "6, abc"}, "target_choices"),
    ({"target_choices": "6, 8"}, "target_choices"),
    ({"title": "   "}, "title"),
    ({"title": "т" * 129}, "title"),
    ({"task_text": "з" * 4001}, "task_text"),
    ({"why_text": ""}, "why_text"),
    ({"checklist_template": "Строка {unknown}"}, "checklist_template"),
    ({"checklist_template": "Строка {"}, "checklist_template"),
    ({"checklist_template": "Строка }"}, "checklist_template"),
    ({"checklist_template": "Строка {wake_window}"}, "checklist_template"),  # у овощей нет такого параметра
    ({"checklist_template": "Строка {}"}, "checklist_template"),
])
async def test_level_rejects_bad_input_and_keeps_database(world, over, field):
    uid = await setup(world, None)
    before = await get_level(world, "nutrition.vegetables")
    snap_before = (await assignment_of(world, uid, "nutrition")).level_snapshot
    with pytest.raises(ValidationFailed) as exc:
        await edit_level(world, "nutrition.vegetables", **over)
    assert field in exc.value.errors and exc.value.errors[field]
    after = await get_level(world, "nutrition.vegetables")
    assert all(getattr(after, f) == getattr(before, f) for f in TEXT_FIELDS + (
        "target_per_week", "min_start_per_week", "plan_b_target_per_week", "target_choices"))
    assert after.updated_at == before.updated_at
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot == snap_before


async def test_template_placeholders_follow_required_params_and_readonly_fields_ignored(world):
    ok = await edit_level(world, "sleep.wake_window_2h", checklist_template="Подъём в окне {wake_window}!")
    assert ok.changed
    with pytest.raises(ValidationFailed):
        await edit_level(world, "sleep.wake_window_2h", checklist_template="Отбой в {bedtime}")
    with pytest.raises(ValidationFailed):
        await edit_level(world, "sleep.wake_window_2h", checklist_template="Окно {wake_window:>5}")
    # поля «только чтение» из формы не принимаются
    before = await get_level(world, "sleep.wake_window_2h")
    res = await edit_level(world, "sleep.wake_window_2h", key="hacked", tier="advanced", cadence="weekly",
                           rules="{}", required_params="[]", day_mode="any", report_scope="night", position="9")
    after = await get_level(world, "sleep.wake_window_2h")
    assert not res.changed
    assert (after.key, after.tier, after.cadence, after.rules, after.required_params, after.position) == (
        before.key, before.tier, before.cadence, before.rules, before.required_params, before.position)


async def test_target_choices_valid_and_cleared(world):
    await edit_level(world, "nutrition.shopping", target_choices="2, 1", target_per_week="1")
    assert (await get_level(world, "nutrition.shopping")).target_choices == [1, 2]
    await edit_level(world, "nutrition.shopping", target_choices="")
    assert (await get_level(world, "nutrition.shopping")).target_choices is None


# --- 5/6. материалы -----------------------------------------------------------------------------------------------

async def one_item(world, **where) -> ContentItem:
    async with world.session_factory() as s:
        return await s.scalar(select(ContentItem).where(*[getattr(ContentItem, k) == v for k, v in where.items()])
                              .order_by(ContentItem.id))


async def edit_item(world, item: ContentItem, expected=None, **over):
    data = dict(title=item.title, body=item.body or "", url=item.url or "", status=item.status,
                position=str(item.position))
    data.update(over)
    async with world.session_factory() as s:
        try:
            result = await update_content(s, item.id, data, expected or item.updated_at)
            await s.commit()
            return result
        except Exception:
            await s.rollback()
            raise


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "ftp://x/y", "t.me/x", "//t.me/natriumcf/5", "https://t.me/natriumcf/abc",
    "https://t.me/natriumcf", "https://example.com/natriumcf/12", "http://", "https://t.me/natriumcf/5 6",
    "https://t.me/c/123/45", "https://" + "a" * 2001 + ".ru/12",
])
async def test_telegram_post_url_is_validated(world, url):
    item = await one_item(world, source_type="telegram_post")
    with pytest.raises(ValidationFailed) as exc:
        await edit_item(world, item, url=url)
    assert "url" in exc.value.errors
    assert (await one_item(world, id=item.id)).url == item.url


async def test_other_urls_and_ready_requirement(world):
    podcast = await one_item(world, source_type="podcast")
    for bad in ("javascript:alert(1)", "ftp://x.ru", "example.com/ep", "https://exa mple.com", "https:///path",
                "https://user@evil.example/x"):
        with pytest.raises(ValidationFailed):
            await edit_item(world, podcast, url=bad)
    assert (await edit_item(world, podcast, url="https://example.com/ep1?t=90")).changed
    assert (await edit_item(world, await one_item(world, id=podcast.id), url="",
                                         body="Заменили ссылку текстом")).changed
    preparing = await one_item(world, status="preparing")
    with pytest.raises(ValidationFailed) as exc:
        await edit_item(world, preparing, status="ready", url="", body="")
    assert "status" in exc.value.errors
    with pytest.raises(ValidationFailed):
        await edit_item(world, preparing, status="bogus")
    for field, value in (("position", "1000"), ("position", "-1"), ("title", ""), ("title", "я" * 301),
                         ("body", "я" * 4001)):
        with pytest.raises(ValidationFailed) as exc:
            await edit_item(world, preparing, **{field: value})
        assert field in exc.value.errors
    assert (await edit_item(world, preparing, status="ready", body="Текст готов")).changed


async def test_content_edit_is_visible_to_bot_services_immediately(world):
    post = await one_item(world, source_type="telegram_post", topic="nutrition", role="library")
    await edit_item(world, post, title="Новое название", url="https://t.me/natriumcf/4000", position="0")
    async with world.session_factory() as s:
        items = await library.topic_items(s, "nutrition")
        t = await load_texts(s, ["content.preparing"])
        line = item_line(t, next(i for i in items if i.id == post.id))
    assert "https://t.me/natriumcf/4000" in line and "Новое название" in line
    fresh = await one_item(world, id=post.id)
    await edit_item(world, fresh, status="preparing")
    async with world.session_factory() as s:
        t = await load_texts(s, ["content.preparing"])
        line = item_line(t, await s.get(ContentItem, post.id))
    assert "Новое название" in line and "https://t.me/natriumcf/4000" not in line

    # материал уровня: карточка «Как» показывает новое тело сразу
    uid = await setup(world, None)
    a = await assignment_of(world, uid, "nutrition")
    async with world.session_factory() as s:
        item = ContentItem(key="test-how", level_id=a.level_id, topic="nutrition", role="how", source_type="guide",
                           title="Гайд", body="старый текст", status="ready", position=0)
        s.add(item)
        await s.commit()
        await s.refresh(item)
    item = await one_item(world, key="test-how")
    await edit_item(world, item, body="совсем новый текст")
    async with world.session_factory() as s:
        (card,) = await render_card(s, await s.get(Assignment, a.id), "how", copy_enabled=False, channel="@natriumcf")
    assert "совсем новый текст" in card.body and "старый текст" not in card.body


async def test_list_content_filters_and_levels_readiness(world):
    async with world.session_factory() as s:
        every = await list_content(s, page_size=500)
        total = len(every.rows)
        assert every.total == total > 50 and (await list_content(s)).pages == 2
        assert (await list_content(s, status="preparing")).total == sum(r.item.status == "preparing" for r in every.rows)
        assert (await list_content(s, topic="nutrition", role="library")).total == sum(
            1 for r in every.rows if r.item.topic == "nutrition" and r.item.role == "library")
        assert (await list_content(s, role="bogus")).total == total  # неизвестный фильтр игнорируется
        lvl = next(r.item.level_id for r in every.rows if r.item.level_id)
        assert (await list_content(s, level_id=lvl)).total == sum(r.item.level_id == lvl for r in every.rows)
        small = await list_content(s, page=999, page_size=40)
        assert (small.page, small.pages, len(small.rows)) == (3, 3, total - 80)
        level = (await s.scalars(select(Level).where(Level.key == "nutrition.vegetables"))).one()
        s.add(ContentItem(key="lv-prep", level_id=level.id, topic="nutrition", role="deep", source_type="card",
                          title="Карточка", status="preparing", position=0))
        s.add(ContentItem(key="lv-ready", level_id=level.id, topic="nutrition", role="why", source_type="card",
                          title="Готово", body="x", status="ready", position=1))
        await s.commit()
        rows = {r.level.key: r for r in await list_levels(s)}
        assert len(rows) == 24
        veg = rows["nutrition.vegetables"]
        assert veg.preparing_items >= 1 and veg.ready_items >= 1 and not veg.ready
        preparing = {k for k, r in rows.items() if not r.ready}
        assert "nutrition.vegetables" in preparing
        assert {r.level.key for r in await list_levels(s, readiness="preparing")} == preparing
        assert {r.level.key for r in await list_levels(s, readiness="ready")} == set(rows) - preparing
        assert {r.level.key for r in await list_levels(s, "nutrition", "preparing")} == {
            k for k in preparing if k.startswith("nutrition.")}
        assert len(await list_levels(s, "sleep")) == 8
        assert len(await list_levels(s, "bogus", "bogus")) == 24
        assert [r.level.position for r in await list_levels(s, "activity")] == list(range(1, 9))


# --- 6. челленджи и тексты бота ---------------------------------------------------------------------------------------

async def test_challenge_text_only(world):
    async with world.session_factory() as s:
        ch = (await list_challenges(s))[0]
        position, stamp = ch.position, ch.updated_at
        with pytest.raises(ValidationFailed):
            await update_challenge(s, ch.id, {"text": "  "}, stamp)
        with pytest.raises(ValidationFailed):
            await update_challenge(s, ch.id, {"text": "я" * 1001}, stamp)
        res = await update_challenge(s, ch.id, {"text": "Новый челлендж", "position": "99", "key": "x"}, stamp)
        await s.commit()
        assert res.changed and res.obj.text == "Новый челлендж" and res.obj.position == position


async def test_bot_text_validation_and_visibility(world):
    async with world.session_factory() as s:
        row = await s.get(BotText, "access.active")
        stamp = row.updated_at
    bad = {
        "{nope} открыто": "{nope}", "Привет { мир": "скоб", "<script>alert(1)</script>": "script",
        "<b>не закрыто": "не закрыт", "<b><i>криво</b></i>": "закрыт", "<a href=\"javascript:x\">x</a>": "http",
        "<a href=\"https://x.ru\" onclick=\"y\">x</a>": "onclick", "": "заполни", "я" * 4097: "4096",
        "<!-- c -->": "комментар", "<b/>": "парным", "до {ends_on.__class__}": "ends_on.__class__",
    }
    for body, hint in bad.items():
        async with world.session_factory() as s:
            with pytest.raises(ValidationFailed) as exc:
                await update_bot_text(s, "access.active", body, stamp)
        assert hint in exc.value.errors["body"], body
    async with world.session_factory() as s:
        assert (await s.get(BotText, "access.active")).body == "✅ Доступ открыт до {ends_on}."
    async with world.session_factory() as s:
        res = await update_bot_text(
            s, "access.active", '<b>Открыто</b> до {ends_on} · <a href="https://t.me/x">чат</a> &lt;3', stamp)
        await s.commit()
    assert res.changed
    async with world.session_factory() as s:  # бот читает БД на каждый вызов
        shown = await text(s, "access.active", ends_on="1 января")
    assert shown == '<b>Открыто</b> до 1 января · <a href="https://t.me/x">чат</a> &lt;3'
    # ключ вне сида: допустимые плейсхолдеры — из текущего тела
    async with world.session_factory() as s:
        s.add(BotText(key="custom.note", description="тест", body="Привет, {name}"))
        await s.commit()
        stamp2 = (await s.get(BotText, "custom.note")).updated_at
        with pytest.raises(ValidationFailed):
            await update_bot_text(s, "custom.note", "Привет, {other}", stamp2)
        assert (await update_bot_text(s, "custom.note", "Здравствуй, {name}", stamp2)).changed


async def test_list_bot_texts_search_and_prefix(world):
    async with world.session_factory() as s:
        everything = await list_bot_texts(s)
        assert everything.total > 100 and "access" in everything.prefixes and "survey" in everything.prefixes
        by_prefix = await list_bot_texts(s, prefix="survey", page_size=200)
        assert by_prefix.rows and all(r.key.startswith("survey.") for r in by_prefix.rows)
        found = await list_bot_texts(s, q="Как прошёл этап")
        assert [r.key for r in found.rows] == ["survey.q.mood"]
        assert (await list_bot_texts(s, q="ACCESS.ACTIVE")).rows[0].key == "access.active"
        assert (await list_bot_texts(s, q="100%_нет такого")).total == 0
        last = await list_bot_texts(s, page=999, page_size=10)
        assert last.page == last.pages and len(last.rows) >= 1


# --- 7. порядок уровней -----------------------------------------------------------------------------------------------

async def position_map(world, direction: str) -> dict[str, int]:
    async with world.session_factory() as s:
        return {lv.key: lv.position for lv in (await s.scalars(select(Level).where(Level.direction_code == direction)))}


async def do_move(world, key, target, expected):
    level = await get_level(world, key)
    async with world.session_factory() as s:
        try:
            result = await move_level(s, level.id, target, expected)
            await s.commit()
            return result
        except Exception:
            await s.rollback()
            raise


async def test_move_unassigned_levels_is_idempotent_and_guarded(world):
    await setup(world, None)  # назначены уровни 1 каждого направления
    before = await position_map(world, "nutrition")
    assert before["nutrition.protein"] == 3 and before["nutrition.plate"] == 4
    res = await do_move(world, "nutrition.protein", 4, 3)
    assert res.changed
    after = await position_map(world, "nutrition")
    assert (after["nutrition.protein"], after["nutrition.plate"]) == (4, 3)
    assert sorted(after.values()) == list(range(1, 9))
    # повтор той же формы не сдвигает второй раз
    assert not (await do_move(world, "nutrition.protein", 4, 3)).changed
    assert await position_map(world, "nutrition") == after
    # устаревшая позиция при другой цели — конфликт
    with pytest.raises(EditConflict):
        await do_move(world, "nutrition.protein", 5, 3)
    # назначенный уровень (1) и сосед (2) не переставляются
    with pytest.raises(ValidationFailed) as exc:
        await do_move(world, "nutrition.shopping", 1, 2)
    assert ORDER_LOCKED_MESSAGE in exc.value.errors["target_position"]
    with pytest.raises(ValidationFailed):
        await do_move(world, "nutrition.vegetables", 2, 1)
    # граница main/advanced: 6 ↔ 7
    with pytest.raises(ValidationFailed) as exc:
        await do_move(world, "nutrition.snack_formula", 7, 6)
    assert "границ" in exc.value.errors["target_position"]
    # не соседняя позиция и несуществующая
    with pytest.raises(ValidationFailed):
        await do_move(world, "nutrition.water", 8, 5)
    with pytest.raises(ValidationFailed):
        await do_move(world, "nutrition.mindful_eating", 9, 8)
    assert await position_map(world, "nutrition") == after
    # список подсказывает, куда двигать
    async with world.session_factory() as s:
        rows = {r.level.key: r for r in await list_levels(s, "nutrition")}
    assert rows["nutrition.vegetables"].total_assignments == 1 and rows["nutrition.vegetables"].active_assignments == 1
    assert not rows["nutrition.shopping"].can_move_up and rows["nutrition.plate"].can_move_up
    assert not rows["nutrition.snack_formula"].can_move_down and rows["nutrition.water"].can_move_down


# --- 8. конфликт правки -------------------------------------------------------------------------------------------------

async def test_stale_edit_conflicts_but_resubmit_succeeds(world):
    level = await get_level(world, "activity.walk_20")
    stale = level.updated_at
    first = await edit_level(world, "activity.walk_20", expected=stale, title="Прогулка: правка 1")
    assert first.changed
    with pytest.raises(EditConflict) as exc:
        await edit_level(world, "activity.walk_20", expected=stale, title="Прогулка: правка 2")
    assert "обнови страницу" in exc.value.message
    assert (await get_level(world, "activity.walk_20")).title == "Прогулка: правка 1"
    # повтор того же сабмита с тем же (устаревшим) штампом — успех без изменений
    again = await edit_level(world, "activity.walk_20", expected=stale, title="Прогулка: правка 1")
    assert not again.changed and again.assignments_updated == 0
    # ISO-строка из формы работает так же; мусор вместо штампа считается устаревшим
    current = await get_level(world, "activity.walk_20")
    assert (await edit_level(world, "activity.walk_20", expected=current.updated_at.isoformat(),
                             title="Прогулка: правка 3")).changed
    with pytest.raises(EditConflict):
        await edit_level(world, "activity.walk_20", expected="not-a-date", title="Прогулка: правка 4")

    item = await one_item(world, source_type="podcast")
    stale_item = item.updated_at
    await edit_item(world, item, expected=stale_item, title="Выпуск 1")
    with pytest.raises(EditConflict):
        await edit_item(world, item, expected=stale_item, title="Выпуск 2")
    assert not (await edit_item(world, item, expected=stale_item, title="Выпуск 1")).changed

    async with world.session_factory() as s:
        ch = (await list_challenges(s))[0]
        old = ch.updated_at
        await update_challenge(s, ch.id, {"text": "Правка 1"}, old)
        await s.commit()
    async with world.session_factory() as s:
        with pytest.raises(EditConflict):
            await update_challenge(s, ch.id, {"text": "Правка 2"}, old)
        assert not (await update_challenge(s, ch.id, {"text": "Правка 1"}, old)).changed
        assert (await s.get(MiniChallenge, ch.id)).text == "Правка 1"

    async with world.session_factory() as s:
        old = (await s.get(BotText, "access.none")).updated_at
        await update_bot_text(s, "access.none", "Первая {contact_line}", old)
        await s.commit()
    async with world.session_factory() as s:
        with pytest.raises(EditConflict):
            await update_bot_text(s, "access.none", "Вторая {contact_line}", old)
        assert not (await update_bot_text(s, "access.none", "Первая {contact_line}", old)).changed
