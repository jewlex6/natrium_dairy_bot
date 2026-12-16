from uuid import uuid4

import pytest

from natrium.services.nutrition import corrections
from natrium.services.nutrition.meals import Item, make_food


def _part(name, *, grams=50, source="ai", estimated=True):
    return Item(id=str(uuid4()), name=name, grams=grams, source=source, estimated=estimated,
                per100={"kcal": 100, "protein": 10, "fat": 0, "carbs": 15})


@pytest.mark.parametrize(("text", "command"), [
    ("Риса было 120 г.", corrections.Correction("mass", "риса", 120)),
    ("измени массу риса на 125,5 гр", corrections.Correction("mass", "риса", 125.5)),
    ("Поправь рис до 100 г.", corrections.Correction("mass", "рис", 100)),
    ("измени вес риса на 120 граммов", corrections.Correction("mass", "риса", 120)),
    ("уменьши рис до 80 г", corrections.Correction("mass", "рис", 80)),
    ("увеличь рис до 180 г", corrections.Correction("mass", "рис", 180)),
    ("Риса было не 150, а 120 грамм.", corrections.Correction("mass", "риса", 120)),
    ("Риса было не 150,5 г, а 120,5 г.", corrections.Correction("mass", "риса", 120.5)),
    ("рис — 120 г", corrections.Correction("mass", "рис", 120)),
    ("рис 120 г", corrections.Correction("mass", "рис", 120)),
    ("Сделай рис 120 грамм.", corrections.Correction("mass", "рис", 120)),
    ("Рис, 120,5 грамма.", corrections.Correction("mass", "рис", 120.5)),
    ("Рис: 120 г.", corrections.Correction("mass", "рис", 120)),
    ("Сделай рис-пилав – 120 г.", corrections.Correction("mass", "рис-пилав", 120)),
    ("творог 5% 120 г", corrections.Correction("mass", "творог 5%", 120)),
    ("убери масло", corrections.Correction("remove", "масло")),
    ("Добавь яйцо!", corrections.Correction("add", "яйцо")),
    ("Добавь творог 5% 120,5 г.", corrections.Correction("add", "творог 5% 120,5 г")),
])
def test_one_correction_parses(text, command):
    assert corrections.parse(text) == command


@pytest.mark.parametrize("text", [
    "рис 0 г", "рис 100001 г", "замени всю тарелку",
    "уменьши рис на 80 г", "увеличь рис на 20 г", "поправь рис на 100 г",
    "рис -120 г", "рис - 120 г", "рис −120 г", "рис —120 г", "рис — -120 г", "рис: - 120 г",
    "сделай рис до 120 г", "рис не 120 г", "риса было не 150, а -120 грамм",
    "рис 120, 80 г", "рис 120г: 80 г",
    "рис 120 г, масло 30 г", "рис 120 г масло 30 г", "поправь рис до 120 г и убери масло",
    "убери масло и 120 г риса", "убери масло, рис 120 г",
    "добавь яйцо и убери рис", "добавь яйцо 50 г, рис 120 г", "добавь яйцо 50 г рис 120 г",
    "добавь яйцо -50 г", "добавь яйцо −50 г",
    "куриного филе было -120 г", "не куриного филе было 120 г",
    "куриного филе было 120 г, оливкового масла 10 г",
])
def test_invalid_correction_is_not_applied(text):
    with pytest.raises(ValueError):
        corrections.parse(text)


def test_inflection_and_repeated_names_leave_a_choice():
    items = [_part("Рис"), _part("Рис с овощами"), _part("Масло оливковое")]
    assert corrections.candidates(items, "риса") == [0, 1]
    assert corrections.candidates(items, "мАсло") == [2]
    assert corrections.candidates(items, "соль") == []
    assert corrections.candidates(items, corrections.parse("поправь рис до 120 г").target) == [0, 1]
    assert corrections.candidates(items, corrections.parse("сделай рис с овощами 120 г").target) == [1]


@pytest.mark.parametrize(("text", "name", "other"), [
    ("куриного филе было 120 г", "Куриное филе", "Куриная грудка"),
    ("оливкового масла было 10 г", "Оливковое масло", "Подсолнечное масло"),
    ("убери куриную грудку", "Куриная грудка", "Куриная голень"),
    ("варёного риса было 100 г", "Варёный рис", "Рис с овощами"),
])
def test_inflected_adjective_matches_with_another_word(text, name, other):
    target = corrections.parse(text).target
    assert corrections.candidates([_part(name), _part(other)], target) == [0]


def test_adjective_matching_keeps_ambiguity_and_requires_the_same_stem():
    items = [_part("Куриное филе"), _part("Куриное филе копчёное"), _part("Куриное филе-гриль")]
    assert corrections.candidates(items, "куриного филе") == [0, 1, 2]
    assert corrections.candidates(items, "куриного") == []
    assert corrections.candidates([_part("Куриное филе"), _part("Куриный")], "кури филе") == []
    assert corrections.candidates([_part("Оливковое масло"), _part("Оливковый рассол")], "оливного масла") == []


def test_local_corrections_preserve_unrelated_items_and_ids():
    rice, oil = _part("Рис"), _part("Масло")
    corrected = corrections.apply([rice, oil], rice, corrections.parse("риса было 120 г"))
    assert corrected == [rice.model_copy(update={"grams": 120, "estimated": False}), oil]
    assert corrections.apply(corrected, oil, corrections.parse("убери масло")) == [corrected[0]]
    with pytest.raises(ValueError, match="хотя бы один"):
        corrections.apply([oil], oil, corrections.parse("убери масло"))


def test_addition_accepts_only_one_new_position():
    rice, egg = _part("Рис"), _part("Яйцо", source="manual", estimated=False)
    with pytest.raises(ValueError, match="один продукт"):
        corrections.add([rice], make_food("Два продукта", [rice, egg]))
    before = [rice]
    current, added = corrections.add(before, make_food("Яйцо", [egg]))
    assert before == [rice]
    assert current == rice
    assert added.id not in {rice.id, egg.id}
    assert added.model_dump(exclude={"id"}) == {**egg.model_dump(exclude={"id"}), "source": "ai"}
