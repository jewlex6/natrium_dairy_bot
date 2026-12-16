import copy

from sqlalchemy import func, select

from natrium.models import BotText, ContentItem, Level
from natrium.seed import catalog_data
from natrium.services.catalog import catalog_counts, ordered_levels, seed_catalog
from natrium.services.content_links import validate_url

EXPECTED_ORDER = {
    "nutrition": ["vegetables", "shopping", "protein", "plate", "water", "snack_formula", "meal_prep", "mindful_eating"],
    "sleep": ["wake_window_2h", "duration_7h", "no_screens_30", "wake_window_1h", "morning_daylight",
              "consistent_bedtime", "caffeine_cutoff", "evening_ritual"],
    "activity": ["walk_20", "walk_30", "strength_mini", "sitting_breaks", "walk_40", "three_activities",
                 "walk_50", "active_weekend"],
}


async def test_seed_loads_24_levels_in_order(session):
    await seed_catalog(session)
    await session.commit()
    levels = await ordered_levels(session)
    assert len(levels) == 24
    for direction, slugs in EXPECTED_ORDER.items():
        got = [lv for lv in levels if lv.direction_code == direction]
        assert [lv.key for lv in got] == [f"{direction}.{s}" for s in slugs]
        assert [lv.position for lv in got] == list(range(1, 9))
        assert [lv.tier for lv in got] == ["main"] * 6 + ["advanced"] * 2
    # направления идут в порядке питание → сон → активность
    assert [lv.direction_code for lv in levels[::8]] == ["nutrition", "sleep", "activity"]


async def test_frequency_exceptions(session):
    await seed_catalog(session)
    by_key = {lv.key: lv for lv in await ordered_levels(session)}

    veg = by_key["nutrition.vegetables"]
    assert (veg.cadence, veg.target_per_week, veg.min_start_per_week, veg.day_mode) == ("daily", 6, 3, "any")

    for key in ("nutrition.shopping", "nutrition.meal_prep"):  # «1 или 2 раза в неделю»
        lv = by_key[key]
        assert lv.cadence == "weekly" and lv.target_choices == [1, 2] and lv.day_mode == "pick_days"

    strength = by_key["activity.strength_mini"]
    assert (strength.cadence, strength.target_per_week, strength.plan_b_target_per_week) == ("weekly", 2, 1)

    breaks = by_key["activity.sitting_breaks"]  # 4 дня (от 2), рабочие дни
    assert (breaks.target_per_week, breaks.min_start_per_week, breaks.day_mode) == (4, 2, "workdays")

    three = by_key["activity.three_activities"]  # 2 силовые + 1 новая
    comp = three.rules["composition"]
    assert three.cadence == "weekly" and three.target_per_week == 3
    assert [(c["kind"], c["count"]) for c in comp] == [("strength", 2), ("other", 1)]
    assert sum(c["count"] for c in comp) == three.target_per_week
    assert three.plan_b_target_per_week == 2

    assert by_key["activity.active_weekend"].target_per_week == 1
    assert by_key["nutrition.mindful_eating"].target_per_week == 5

    # сон: параметры и отметка за ночь
    w = by_key["sleep.wake_window_2h"]
    assert w.report_scope == "night" and w.required_params[0]["key"] == "wake_window_start"
    assert "{wake_window}" in w.checklist_template and w.rules["wake_window_minutes"] == 120
    assert by_key["sleep.consistent_bedtime"].required_params[0] == {
        "key": "bedtime", "kind": "time", "label": "Своё время отбоя", "required": True}
    assert by_key["sleep.morning_daylight"].report_scope == "day"

    # у каждого уровня есть План Б и «Зачем»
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
    txt = await session.get(BotText, "start.welcome")
    txt.body = "Привет от админа"
    await session.commit()

    # Сид обновился: why_text у того же уровня и title у другого — эти поля админ не трогал.
    levels = copy.deepcopy(catalog_data.LEVELS)
    levels[0]["why_text"] = "Новый текст «Зачем» из сида"
    levels[0]["title"] = "Овощи — новый заголовок сида"
    levels[2]["title"] = "Белок — новый заголовок сида"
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
    assert (await session.get(BotText, "start.welcome")).body == "Привет от админа"

    # третий прогон тем же сидом ничего не меняет
    report = await seed_catalog(session)
    await session.commit()
    assert report.created == {} and report.updated_fields == {}
    assert await session.scalar(select(func.count()).select_from(Level)) == 24


async def test_levels_have_track_and_mini_challenges_seeded(session):
    from natrium.models import MiniChallenge

    await seed_catalog(session)
    await session.commit()
    levels = {lv.key: lv for lv in await ordered_levels(session)}
    assert all(lv.rules.get("track") for lv in levels.values())
    assert levels["activity.walk_20"].rules["track"] == levels["activity.walk_50"].rules["track"] == "walk"
    assert levels["sleep.no_screens_30"].rules["track"] == levels["sleep.evening_ritual"].rules["track"]
    assert levels["nutrition.vegetables"].rules["track"] != levels["nutrition.shopping"].rules["track"]
    challenges = (await session.scalars(select(MiniChallenge).order_by(MiniChallenge.position))).all()
    assert [c.position for c in challenges] == list(range(1, 17))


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
