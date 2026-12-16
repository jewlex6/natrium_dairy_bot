"""Расчёт базовой нормы AMBAL для взрослых."""

from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext
from typing import Literal

from natrium.services.nutrition.profile import Profile

METHOD = "ambal-average-v1"
DAILY_METHOD = "ambal-daily-v1"
Mode = Literal["average", "daily"]
METHOD_BY_MODE = {"average": METHOD, "daily": DAILY_METHOD}
STEPS_BASE = {"low": Decimal("1.2"), "moderate": Decimal("1.4"), "high": Decimal("1.55")}
GOAL_MULTIPLIER = {"gain": Decimal("1.10"), "maintain": Decimal(1), "cut": Decimal("0.85")}


def round_whole(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def calculate_targets(profile: Profile, mode: Mode = "average") -> tuple[dict[str, int], Decimal]:
    with localcontext(prec=28, rounding=ROUND_HALF_EVEN):
        height = Decimal(str(profile.height_cm))
        weight = Decimal(str(profile.weight_kg))
        pal = STEPS_BASE[profile.steps]
        if mode == "average":
            workout_minutes = profile.workouts_per_week * profile.workout_minutes
            bonus = min(Decimal("0.25"), (Decimal(1) / 1500) * workout_minutes)
            pal = min(Decimal("1.9"), pal + bonus)
        resting = (
            Decimal("9.99") * weight + Decimal("6.25") * height - Decimal("4.92") * profile.age
            + (5 if profile.sex == "male" else -161)
        )
        kcal = round_whole(resting * pal * GOAL_MULTIPLIER[profile.goal] / 10) * 10
        if not 800 <= kcal <= 6000:
            raise ValueError("Не получилось надёжно оценить калорийность по этим данным")

        protein = round_whole(min(weight, 25 * (height / 100) ** 2) * 2)
        fat = round_whole(kcal * Decimal("0.25") / 9)
        carbs = round_whole(Decimal(kcal - 4 * protein - 9 * fat) / 4)
        if carbs < 0:
            raise ValueError("Не получилось распределить КБЖУ")

        return {"kcal": kcal, "protein": protein, "fat": fat, "carbs": carbs}, pal
