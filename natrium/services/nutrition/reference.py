"""Exact local matches for pure substances, with no external food database.

Water contributes zero macronutrients. Fully digestible sugar and pure oil
use the conventional 4 kcal/g carbohydrate and 9 kcal/g fat factors used
by this application's energy plausibility check. The 100 g macro amounts
follow from the definitions of the pure substances. These numbers do not
describe commercial products, blends, or prepared dishes.
"""

from natrium.services.nutrition.meals import Nutrients

_WATER = Nutrients(kcal=0, protein=0, fat=0, carbs=0)
_SUCROSE = Nutrients(kcal=400, protein=0, fat=0, carbs=100)
_PURE_OIL = Nutrients(kcal=900, protein=0, fat=100, carbs=0)
_REFERENCE = {
    "вода": _WATER,
    "питьевая вода": _WATER,
    "plain water": _WATER,
    "water": _WATER,
    "сахар-песок": _SUCROSE,
    "сахароза": _SUCROSE,
    "sucrose": _SUCROSE,
    "чистое растительное масло": _PURE_OIL,
    "pure vegetable oil": _PURE_OIL,
}


def lookup(name: str) -> dict[str, float] | None:
    key = " ".join(name.casefold().split())
    match = _REFERENCE.get(key)
    return match.model_dump() if match is not None else None
