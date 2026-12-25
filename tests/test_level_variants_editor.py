"""Редактор публикует альтернативу только после явного сохранения валидной формы."""

from html.parser import HTMLParser

import pytest

from sqlalchemy import select

from natrium.models import Level
from natrium.services import assignments as asg
from natrium.services.catalog_admin import ValidationFailed, validate_level
from natrium.services.level_variants import ALTERNATIVE_RULE, VARIANT_OPTIONS
from tests.test_admin_catalog import assignment_of, edit_level, form, get_level
from tests.test_admin_web import app, client, level_form_data, login
from tests.test_level_variants import alternative
from tests.test_progression import setup


class AlternativeTitleInput(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values: list[str | None] = []

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            attributes = dict(attrs)
            if attributes.get("name") == "alt_title":
                self.values.append(attributes.get("value"))


async def test_editor_enables_and_disables_alternative_and_old_assignment_follows_main_text(world, client):
    key = "nutrition.drinks"
    async with world.session_factory.begin() as s:
        seeded = await s.scalar(select(Level).where(Level.key == key))
        seeded.rules = {**seeded.rules, "alternatives": ["Историческая подсказка"]}
    level = await get_level(world, key)
    assert level.rules["alternatives"]
    assert VARIANT_OPTIONS not in asg.level_snapshot(level)
    uid = await setup(world, {key: {"days": list(range(6))}})
    old = await assignment_of(world, uid, "nutrition")
    csrf = await login(client)
    path = f"/catalog/levels/{level.id}?direction=nutrition"
    page = await client.get(path)
    assert 'name="alt_enabled"' in page.text
    assert '<option value="0" selected>' in page.text

    data = await level_form_data(client, level, csrf, **alternative(alt_checklist_template="{bedtime}"))
    invalid = await client.post(path, data=data)
    assert invalid.status_code == 422
    assert "не поддерживает подстановки" in invalid.text
    assert ALTERNATIVE_RULE not in (await get_level(world, key)).rules

    data.update(title="Новая версия основного текста", alt_checklist_template="Обеденная практика")
    saved = await client.post(path, data=data)
    assert saved.status_code == 303
    # выданное задание — основная ветка: название догоняет каталог, условия и вариантов выбора в нём нет
    assert "n=1" in saved.headers["location"]
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot == {
        **old.level_snapshot, "title": "Новая версия основного текста",
    }
    level = await get_level(world, key)
    assert level.rules["alternatives"] and level.rules[ALTERNATIVE_RULE]["title"] == data["alt_title"]
    assert data["alt_title"] in (await client.get("/catalog/levels?direction=nutrition")).text
    page = await client.get(path)
    assert '<option value="1" selected>' in page.text
    title_input = AlternativeTitleInput()
    title_input.feed(page.text)
    assert title_input.values == [data["alt_title"]]

    data = await level_form_data(client, level, csrf, alt_enabled="0")
    assert (await client.post(path, data=data)).status_code == 303
    level = await get_level(world, key)
    assert VARIANT_OPTIONS not in asg.level_snapshot(level)
    assert level.rules["alternatives"] and ALTERNATIVE_RULE not in level.rules


@pytest.mark.parametrize(("overrides", "error"), [
    ({"alt_title": ""}, "alt_title"),
    ({"alt_cadence": "monthly"}, "alt_cadence"),
    ({"alt_report_scope": "night"}, "alt_report_scope"),
    ({"alt_plan_b_target_per_week": "4"}, "alt_plan_b_target_per_week"),
    ({"alt_min_start_per_week": "3"}, "alt_min_start_per_week"),
    ({"alt_target_choices": "1, 3"}, "alt_target_choices"),
    ({"alt_cadence": "daily", "alt_target_choices": "2, 3"}, "alt_target_choices"),
])
async def test_alternative_editor_rejects_incompatible_parameters(world, overrides, error):
    level = await get_level(world, "nutrition.drinks")
    with pytest.raises(ValidationFailed) as exc:
        validate_level(level, form(level, **alternative(**overrides)))
    assert error in exc.value.errors


async def test_main_levels_cannot_enable_an_alternative_or_change_the_composition_target(world):
    level = await get_level(world, "activity.combined_training")
    # Историческое основное задание с фиксированным составом 2+1.
    level.key = "activity.three_activities"
    level.position = 6
    level.tier = "main"
    level.target_per_week = 3
    level.target_choices = None
    level.min_start_per_week = None
    level.rules = {"composition": [
        {"kind": "strength", "count": 2}, {"kind": "other", "count": 1},
    ]}
    with pytest.raises(ValidationFailed) as exc:
        validate_level(level, form(level, **alternative(), target_per_week="4", target_choices="4, 5"))
    assert exc.value.errors.keys() >= {"alt_enabled", "target_per_week", "target_choices"}


async def test_level_edit_keeps_position_fixed_and_alternative_with_its_level(world):
    key = "activity.walk_60"
    await edit_level(world, key, **alternative())
    level = await get_level(world, key)
    await edit_level(world, key, title="Прогулка с вариантом")
    saved = await get_level(world, key)
    assert saved.position == level.position
    assert asg.level_snapshot(saved)[VARIANT_OPTIONS]["alternative"]["title"] == "Движение в обед"
    assert VARIANT_OPTIONS not in asg.level_snapshot(await get_level(world, "activity.walk_75"))


@pytest.mark.parametrize("key", [
    "nutrition.daily_portions", "sleep.consistent_schedule", "activity.combined_training",
])
async def test_last_advanced_level_can_publish_alternative(world, key):
    await edit_level(world, key, **alternative())
    level = await get_level(world, key)
    snapshot = asg.level_snapshot(level)
    assert snapshot[VARIANT_OPTIONS]["alternative"]["title"] == "Движение в обед"
    assert "composition_version" not in snapshot[VARIANT_OPTIONS]["alternative"]
    if key == "activity.combined_training":
        assert snapshot[VARIANT_OPTIONS]["main"]["composition_version"] == 2


@pytest.mark.parametrize(("overrides", "field"), [
    ({"target_per_week": "3", "target_choices": "3, 4"}, "target_per_week"),
    ({"target_choices": "4, 6"}, "target_choices"),
    ({"min_start_per_week": "2"}, "min_start_per_week"),
    ({"plan_b_target_per_week": "2"}, "plan_b_target_per_week"),
])
async def test_final_composition_editor_preserves_valid_training_terms(world, overrides, field):
    level = await get_level(world, "activity.combined_training")
    with pytest.raises(ValidationFailed) as exc:
        validate_level(level, form(level, **overrides))
    assert field in exc.value.errors


async def test_weekly_alternative_can_have_lower_start_frequency(world):
    level = await get_level(world, "nutrition.drinks")
    data = validate_level(level, form(level, **alternative(alt_min_start_per_week="1")))
    assert data["rules"][ALTERNATIVE_RULE]["min_start_per_week"] == 1
