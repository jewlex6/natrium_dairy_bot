"""Контрольные примеры расчёта, редактирования и масштабирования блюда."""

from uuid import uuid4

import pytest

from natrium.services.nutrition.meals import (
    Item, Nutrients, add_item, make_food, portion_totals, remove_item, replace_item, scale_items,
)


def _part(grams=150, **fields):
    return Item(
        id=str(uuid4()), name="Рис", grams=grams, source="manual", estimated=False,
        per100=Nutrients(**{"kcal": 200, "protein": 10.5, "fat": 4.2, "carbs": 30, **fields}),
    )


def test_fractional_portion_and_shared_scaling():
    part = _part()
    assert portion_totals([part]) == {"kcal": 300, "protein": 15.75, "fat": 6.3, "carbs": 45}
    [scaled] = scale_items([part], 200)
    assert (scaled.id, scaled.per100, part.grams) == (part.id, part.per100, 150)
    assert portion_totals([scaled]) == {"kcal": 400, "protein": 21, "fat": 8.4, "carbs": 60}


def test_order_add_replace_remove_and_last_item():
    first = _part()
    second = _part(50, kcal=0, protein=0, fat=0, carbs=0)
    items = add_item([first], second)
    assert make_food("Рис и вода", items).per100.kcal == 150
    edited = replace_item(items, second.model_copy(update={"grams": 150}))
    assert [(part.id, part.grams) for part in edited] == [(first.id, 150), (second.id, 150)]
    assert portion_totals(edited) == portion_totals([first])
    assert remove_item(edited, first.id) == [edited[1]]
    with pytest.raises(ValueError):
        remove_item([first], first.id)
    with pytest.raises(ValueError):
        add_item(items, second)


def test_unrounded_aggregate_at_weight_limit():
    parts = [_part(33_333.3333333333), _part(33_333.3333333333), _part(33_333.3333333334)]
    dish = make_food("Рис", parts)
    assert dish.grams == 100_000
    assert dish.per100 == parts[0].per100
    scaled = scale_items([_part(2), _part(3), _part(4)], 100_000)
    assert make_food("Рис", scaled).grams == pytest.approx(100_000)
    with pytest.raises(ValueError):
        add_item(parts, _part(1e-10))
