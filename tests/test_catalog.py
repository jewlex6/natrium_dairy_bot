import copy

from sqlalchemy import func, select

from natrium.models import Assignment, BotText, ContentItem, Level, LevelChallenge, TelegramUser
from natrium.seed import catalog_data
from natrium.services.catalog import catalog_counts, ordered_levels, seed_catalog
from natrium.services.content_links import validate_url

EXPECTED_ORDER = {
    "nutrition": ["vegetables", "protein", "fats", "plate", "water", "meal_prep", "food_diary",
                  "drinks", "daily_portions"],
    "sleep": ["wake_window_2h", "duration_7h", "no_screens_30", "wake_window_1h", "morning_daylight",
              "consistent_bedtime", "duration_8h", "consistent_schedule"],
    "activity": ["walk_20", "strength_mini", "walk_30", "walk_45", "additional_training",
                 "strength_twice", "walk_60", "walk_75", "combined_training"],
}


async def test_seed_loads_26_levels_in_order(session):
    await seed_catalog(session)
    await session.commit()
    levels = await ordered_levels(session)
    assert len(levels) == 26
    for direction, slugs in EXPECTED_ORDER.items():
        got = [lv for lv in levels if lv.direction_code == direction]
        assert [lv.key for lv in got] == [f"{direction}.{s}" for s in slugs]
        assert [lv.position for lv in got] == list(range(1, len(slugs) + 1))
        main = 7 if direction == "nutrition" else 6
        assert [lv.tier for lv in got] == ["main"] * main + ["advanced"] * (len(slugs) - main)
    assert [levels[i].direction_code for i in (0, 9, 17)] == ["nutrition", "sleep", "activity"]


async def test_frequency_exceptions(session):
    await seed_catalog(session)
    by_key = {lv.key: lv for lv in await ordered_levels(session)}
    veg = by_key["nutrition.vegetables"]
    assert (veg.cadence, veg.target_per_week, veg.min_start_per_week, veg.day_mode) == ("daily", 6, 3, "any")
    prep = by_key["nutrition.meal_prep"]
    assert prep.cadence == "weekly" and prep.target_choices == [1, 2] and prep.day_mode == "pick_days"
    strength = by_key["activity.strength_mini"]
    assert (strength.cadence, strength.target_per_week, strength.plan_b_target_per_week) == ("weekly", 1, None)
    for key in ("activity.strength_twice", "activity.additional_training"):
        lv = by_key[key]
        assert (lv.target_per_week, lv.min_start_per_week, lv.plan_b_target_per_week) == (2, 1, 1)
        assert lv.target_choices is None
    final = by_key["activity.combined_training"]
    assert final.cadence == "weekly" and final.target_per_week == 4
    assert final.target_choices == [4, 5] and final.min_start_per_week == 3
    assert [(c["kind"], c["count"]) for c in final.rules["composition"]] == [("strength", 2), ("other", 2)]
    assert final.plan_b_target_per_week == 3

    w = by_key["sleep.wake_window_2h"]
    assert w.report_scope == "night" and w.required_params[0]["key"] == "wake_window_start"
    assert "{wake_window}" in w.checklist_template and w.rules["wake_window_minutes"] == 120
    assert by_key["sleep.consistent_bedtime"].required_params[0] == {
        "key": "bedtime", "kind": "time", "label": "Своё время отбоя", "required": True}
    assert by_key["sleep.morning_daylight"].report_scope == "day"
    assert all(lv.plan_b_text and lv.why_text for lv in by_key.values())


async def test_materials_have_links_or_preparing_state(session):
    await seed_catalog(session)
    items = (await session.scalars(select(ContentItem))).all()
    assert items
    for it in items:
        assert it.status in ("ready", "preparing")
        if it.status == "ready":
            assert it.url and validate_url(it.url, source_type=it.source_type) == it.url
    vegetables_post = next(i for i in items if i.key == "nutrition.vegetables:post-3262")
    assert vegetables_post.url == "https://t.me/natriumcf/3262"
    video = next(i for i in items if i.key == "activity.strength_mini:video-strength-home")
    assert video.status == "preparing"


async def test_reseed_keeps_count_and_admin_edits(session, monkeypatch):
    await seed_catalog(session)
    await session.commit()
    before = await catalog_counts(session)

    lv = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
    lv.title = "Овощи — правка админа"
    lv.target_per_week = 5
    txt = await session.get(BotText, "checklist.none_open")
    txt.body = "Привет от админа"
    await session.commit()

    # Сид обновился: why_text у того же уровня и title у другого — эти поля админ не трогал.
    levels = copy.deepcopy(catalog_data.LEVELS)
    levels[0]["why_text"] = "Новый текст «Зачем» из сида"
    levels[0]["title"] = "Овощи — новый заголовок сида"
    levels[1]["title"] = "Белок — новый заголовок сида"
    monkeypatch.setattr("natrium.services.catalog.LEVELS", levels)

    report = await seed_catalog(session)
    await session.commit()
    assert await catalog_counts(session) == before
    assert report.created == {}

    session.expire_all()
    veg = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
    assert veg.title == "Овощи — правка админа"          # правка сохранена
    assert veg.target_per_week == 5                       # правка сохранена
    assert veg.why_text == "Новый текст «Зачем» из сида"  # нетронутое поле обновилось
    protein = await session.scalar(select(Level).where(Level.key == "nutrition.protein"))
    assert protein.title == "Белок — новый заголовок сида"
    assert (await session.get(BotText, "checklist.none_open")).body == "Привет от админа"

    # третий прогон тем же сидом ничего не меняет
    report = await seed_catalog(session)
    await session.commit()
    assert report.created == {} and report.updated_fields == {}
    assert await session.scalar(select(func.count()).select_from(Level)) == 26


async def places(session) -> dict[tuple[str, int], LevelChallenge]:
    rows = await session.execute(
        select(Level.key, LevelChallenge).join(LevelChallenge, LevelChallenge.level_id == Level.id)
        .execution_options(populate_existing=True))
    return {(key, row.week): row for key, row in rows}


async def test_levels_have_track_and_mini_challenges_seeded(session):
    await seed_catalog(session)
    await session.commit()
    levels = {lv.key: lv for lv in await ordered_levels(session)}
    assert all(lv.rules.get("track") for lv in levels.values())
    assert levels["activity.walk_20"].rules["track"] == levels["activity.walk_75"].rules["track"] == "walk"
    assert levels["sleep.duration_7h"].rules["track"] == levels["sleep.duration_8h"].rules["track"]
    assert levels["nutrition.vegetables"].rules["track"] != levels["nutrition.protein"].rules["track"]
    rows = await places(session)
    assert len(rows) == 2 * len(catalog_data.LEVELS)
    assert sum(row.text is not None for row in rows.values()) == 26
    assert {row.points for row in rows.values()} == {50}
    assert rows["nutrition.plate", 2].text == "Съесть 15+ разных продуктов за один день"
    assert rows["nutrition.water", 2].text is None and rows["sleep.wake_window_1h", 1].text is None


async def test_reseed_keeps_edited_removed_and_filled_challenges(session, monkeypatch):
    await seed_catalog(session)
    await session.commit()
    rows = await places(session)
    rows["nutrition.vegetables", 1].text = "Правка админа"
    rows["nutrition.vegetables", 2].text = None  # админ убрал заводской текст
    rows["nutrition.water", 2].text = "Заполненный пропуск"
    rows["nutrition.protein", 1].points = 90
    await session.commit()

    levels = copy.deepcopy(catalog_data.LEVELS)
    for level in levels:
        level["challenges"] = tuple(f"Сид: {level['key']} {week}" for week in (1, 2))
    monkeypatch.setattr("natrium.services.catalog.LEVELS", levels)
    for _ in range(2):
        report = await seed_catalog(session)
        await session.commit()
    assert not report.created and not report.updated_fields

    rows = await places(session)
    assert rows["nutrition.vegetables", 1].text == "Правка админа"
    assert rows["nutrition.vegetables", 2].text is None
    assert rows["nutrition.water", 2].text == "Заполненный пропуск"
    protein = rows["nutrition.protein", 1]
    assert (protein.text, protein.points) == ("Сид: nutrition.protein 1", 90)


async def test_reseed_keeps_editorial_materials_and_updates_only_seed_fields(session, monkeypatch):
    await seed_catalog(session)
    await session.commit()
    video_key = "activity.strength_mini:video-strength-home"
    video = await session.scalar(select(ContentItem).where(ContentItem.key == video_key))
    video.url = "https://example.invalid/editor-video"
    video.title = "Редакторское видео"
    video.status = "ready"
    video.body = "Редакторские пояснения"
    legacy = await session.scalar(select(ContentItem).where(ContentItem.key == "library:post-3077"))
    legacy.seed_snapshot = None
    legacy.title = "Редакторский заголовок без снимка"
    await session.commit()

    levels = copy.deepcopy(catalog_data.LEVELS)
    strength = next(level for level in levels if level["key"] == "activity.strength_mini")
    material = next(item for item in strength["materials"] if item["slug"] == "video-strength-home")
    material.update(title="Новый заголовок сида", url="https://example.invalid/seed-video")
    strength["materials"].insert(0, catalog_data.card("prep-test", "Новая карточка"))
    monkeypatch.setattr("natrium.services.catalog.LEVELS", levels)
    expected_position = strength["materials"].index(material) + 1

    for _ in range(2):
        await seed_catalog(session)
        await session.commit()
        await session.refresh(video)
        await session.refresh(legacy)
        assert (video.title, video.url, video.status, video.body) == (
            "Редакторское видео", "https://example.invalid/editor-video", "ready", "Редакторские пояснения",
        )
        assert video.position == expected_position
        assert legacy.title == "Редакторский заголовок без снимка"


async def test_reseed_december_catalog_preserves_history_and_edited_order(session, monkeypatch):
    # Simulate the previous seed's eight positions per direction and its old keys.
    legacy_order = {
        "nutrition": ["vegetables", "shopping", "protein", "plate", "water", "snack_formula",
                      "meal_prep", "mindful_eating"],
        "sleep": ["wake_window_2h", "duration_7h", "no_screens_30", "wake_window_1h",
                  "morning_daylight", "consistent_bedtime", "caffeine_cutoff", "evening_ritual"],
        "activity": ["walk_20", "walk_30", "strength_mini", "sitting_breaks", "walk_40",
                     "three_activities", "walk_50", "active_weekend"],
    }
    current = {lv["key"]: lv for lv in catalog_data.LEVELS}
    old_levels = []
    for direction, slugs in legacy_order.items():
        for pos, slug in enumerate(slugs, 1):
            key = f"{direction}.{slug}"
            record = copy.deepcopy(current.get(key, next(
                lv for lv in catalog_data.LEVELS if lv["direction_code"] == direction)))
            record.update(key=key, position=pos, tier="main" if pos <= 6 else "advanced")
            old_levels.append(record)
    with monkeypatch.context() as legacy:
        legacy.setattr("natrium.services.catalog.LEVELS", old_levels)
        await seed_catalog(session)
        await session.commit()
    veg = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
    shopping = await session.scalar(select(Level).where(Level.key == "nutrition.shopping"))
    old_id = shopping.id
    veg.position, shopping.position = shopping.position, veg.position
    veg.title = "Овощи редактора"
    shop_material = await session.scalar(select(ContentItem).where(ContentItem.level_id == old_id).limit(1))
    shop_material.title = "Материал редактора"
    user = TelegramUser(telegram_id=123456)
    session.add(user)
    await session.flush()
    old_snapshot = {"key": shopping.key, "title": shopping.title, "position": 2}
    assignment = Assignment(user_id=user.id, direction_code="nutrition", level_id=old_id,
                            level_snapshot=old_snapshot, status="active")
    session.add(assignment)
    await session.commit()

    await seed_catalog(session)
    await session.commit()
    await session.refresh(veg)
    await session.refresh(shopping)
    await session.refresh(assignment)
    await session.refresh(shop_material)
    assert veg.position == 2 and veg.title == "Овощи редактора"
    assert shopping.id == old_id and not shopping.is_active and shopping.position > 9
    assert assignment.level_id == old_id and assignment.level_snapshot == old_snapshot
    assert shop_material.title == "Материал редактора" and shop_material.level_id == old_id
    active = [lv for lv in await ordered_levels(session) if lv.is_active]
    for direction, slugs in EXPECTED_ORDER.items():
        rows = [lv for lv in active if lv.direction_code == direction]
        assert {lv.key for lv in rows} == {f"{direction}.{slug}" for slug in slugs}
        assert [lv.position for lv in rows] == list(range(1, len(slugs) + 1))
        main_count = 7 if direction == "nutrition" else 6
        assert [lv.tier for lv in rows] == ["main"] * main_count + ["advanced"] * (len(slugs) - main_count)
    count = await catalog_counts(session)
    report = await seed_catalog(session)
    await session.commit()
    assert await catalog_counts(session) == count
    assert not report.created and not report.updated_fields
