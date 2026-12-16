"""Редактор публикует альтернативу только после явного сохранения валидной формы."""

from html.parser import HTMLParser

import pytest

from natrium.services import assignments as asg
from natrium.services.catalog_admin import ValidationFailed, move_level, validate_level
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


async def test_editor_enables_and_disables_alternative_without_touching_old_assignment(world, client):
    key = "nutrition.meal_prep"
    level = await get_level(world, key)
    assert level.rules["alternatives"]
    assert VARIANT_OPTIONS not in asg.level_snapshot(level)
    uid = await setup(world, {key: {"days": [5]}})
    old = await assignment_of(world, uid, "nutrition")
    csrf = await login(client)
    path = f"/catalog/levels/{level.id}"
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
    assert "n=0" in saved.headers["location"]
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot == old.level_snapshot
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
    ({"alt_min_start_per_week": "1"}, "alt_min_start_per_week"),
    ({"alt_target_choices": "1, 3"}, "alt_target_choices"),
    ({"alt_cadence": "daily", "alt_target_choices": "2, 3"}, "alt_target_choices"),
])
async def test_alternative_editor_rejects_incompatible_parameters(world, overrides, error):
    level = await get_level(world, "nutrition.meal_prep")
    with pytest.raises(ValidationFailed) as exc:
        validate_level(level, form(level, **alternative(**overrides)))
    assert error in exc.value.errors


async def test_main_levels_cannot_enable_an_alternative_or_change_the_composition_target(world):
    level = await get_level(world, "activity.three_activities")
    with pytest.raises(ValidationFailed) as exc:
        validate_level(level, form(level, **alternative(), target_per_week="4", target_choices="4, 5"))
    assert exc.value.errors.keys() >= {"alt_enabled", "target_per_week", "target_choices"}


async def test_reordering_unused_levels_keeps_alternative_with_its_level(world):
    key = "activity.walk_50"
    await edit_level(world, key, **alternative())
    level = await get_level(world, key)
    async with world.session_factory() as s:
        await move_level(s, level.id, 8, 7)
        await s.commit()
    moved = await get_level(world, key)
    assert moved.position == 8
    assert asg.level_snapshot(moved)[VARIANT_OPTIONS]["alternative"]["title"] == "Движение в обед"
    assert VARIANT_OPTIONS not in asg.level_snapshot(await get_level(world, "activity.active_weekend"))
