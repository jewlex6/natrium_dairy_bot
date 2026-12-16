"""Состав блюда и расчёты в граммах и на 100 г."""

import re
from fractions import Fraction
from math import nextafter
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

METRICS = ("kcal", "protein", "fat", "carbs")
MAX_GRAMS = 100_000
NutrientAmount = Annotated[float, Field(ge=0, allow_inf_nan=False)]
PositiveAmount = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Nutrients(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kcal: NutrientAmount
    protein: NutrientAmount
    fat: NutrientAmount
    carbs: NutrientAmount


def normalize_entry_id(value: str) -> str:
    if not re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}", value):
        raise ValueError("Ожидается UUID v4")
    parsed = UUID(value)
    if parsed.version != 4:
        raise ValueError("Ожидается UUID v4")
    return str(parsed)


class FoodFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    grams: Annotated[float, Field(gt=0, le=MAX_GRAMS, allow_inf_nan=False)]
    per100: Nutrients

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Недопустимый символ в названии")
        value.encode("utf-8")
        return value

    @field_validator("per100")
    @classmethod
    def limit_per100(cls, value: Nutrients) -> Nutrients:
        if max(value.model_dump().values()) > 10_000:
            raise ValueError("Значение на 100 г превышает допустимое")
        return value


class Item(FoodFields):
    id: str
    source: Literal["manual", "ai", "legacy", "label", "reference"]
    estimated: bool

    _normalize_id = field_validator("id")(normalize_entry_id)


Items = Annotated[list[Item], Field(min_length=1, max_length=15)]


def _mass(items: list[Item]) -> Fraction:
    return sum((Fraction(str(item.grams)) for item in items), Fraction(0))


def _weighted(items: list[Item], metric: str) -> Fraction:
    return sum((
        Fraction(str(item.grams)) * Fraction(str(getattr(item.per100, metric)))
        for item in items
    ), Fraction(0))


def portion_totals(items: list[Item]) -> dict[str, float]:
    return {key: float(_weighted(items, key) / 100) for key in METRICS}


def aggregate(items: list[Item]) -> tuple[float, Nutrients]:
    if not 1 <= len(items) <= 15 or len({item.id for item in items}) != len(items):
        raise ValueError("Проверьте количество и идентификаторы продуктов")
    mass = _mass(items)
    if not 0 < mass <= MAX_GRAMS:
        raise ValueError("Масса блюда должна быть больше 0 и не больше 100 000 г")
    return float(mass), Nutrients(**{key: float(_weighted(items, key) / mass) for key in METRICS})


class Food(FoodFields):
    items: Items

    @model_validator(mode="after")
    def derive_aggregate(self) -> "Food":
        self.grams, self.per100 = aggregate(self.items)
        return self


def make_food(name: str, items: list[Item]) -> Food:
    if not items:
        raise ValueError("У блюда нет продуктов")
    return Food(name=name, grams=items[0].grams, per100=items[0].per100, items=items)


def add_item(items: list[Item], item: Item) -> list[Item]:
    result = [*items, item]
    aggregate(result)
    return result


def _item_position(items: list[Item], item_id: str) -> int:
    item_id = normalize_entry_id(item_id)
    for index, item in enumerate(items):
        if item.id == item_id:
            return index
    raise ValueError("Продукт не найден")


def remove_item(items: list[Item], item_id: str) -> list[Item]:
    index = _item_position(items, item_id)
    result = items[:index] + items[index + 1:]
    aggregate(result)
    return result


def replace_item(items: list[Item], item: Item) -> list[Item]:
    index = _item_position(items, item.id)
    result = [*items[:index], item, *items[index + 1:]]
    aggregate(result)
    return result


def scale_items(items: list[Item], grams: float) -> list[Item]:
    if not 0 < grams <= MAX_GRAMS:
        raise ValueError("Некорректная масса порции")
    mass = _mass(items)
    if mass <= 0:
        raise ValueError("У блюда нет продуктов")
    factor = Fraction(str(grams)) / mass
    weights = [float(Fraction(str(item.grams)) * factor) for item in items]
    # At the upper boundary, a binary float can round a position up by one ULP.
    largest = max(range(len(weights)), key=weights.__getitem__)
    while sum(Fraction(str(weight)) for weight in weights) > MAX_GRAMS:
        weights[largest] = nextafter(weights[largest], 0)
    result = [
        Item.model_validate({**item.model_dump(), "grams": weight})
        for item, weight in zip(items, weights, strict=True)
    ]
    aggregate(result)
    return result


def legacy_item(food: FoodFields, *, previous: Item | None = None) -> Item:
    return Item(
        id=previous.id if previous else str(uuid4()), name=food.name, grams=food.grams, per100=food.per100,
        source=previous.source if previous else "manual",
        estimated=previous.estimated if previous else False,
    )
