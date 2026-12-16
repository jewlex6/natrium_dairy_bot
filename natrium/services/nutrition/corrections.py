"""Ограниченные исправления состава. Распознавание добавки не получает текущий состав."""

import re
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from natrium.services.nutrition.meals import (
    MAX_GRAMS, Food, Item, add_item, remove_item, replace_item,
)

HELP = "Напишите одно изменение, например «риса было 120 г», «убери масло» или «добавь яйцо»."
UNKNOWN = "Такой продукт не найден. Укажите название из состава."
SINGLE_ADDITION = "Укажите один продукт для добавления и его количество."
_AMOUNT = r"[0-9]{1,6}(?:[.,][0-9]{1,10})?"
_UNITS = r"(?:г|гр|грамм(?:а|ов)?)"
_WEIGHT = rf"{_AMOUNT}(?:\s*{_UNITS})?"
# Цифры внутри названия допустимы, но отдельное число может быть массой другой позиции.
_NAME_WORD = rf"(?![0-9]+(?:{_UNITS})?(?![a-zа-я0-9%'\-]))[a-zа-я0-9]+(?:[-'][a-zа-я0-9]+)*%?"
_NAME = rf"{_NAME_WORD}(?:\s+{_NAME_WORD})*?"
_TARGET = rf"(?P<target>{_NAME})"
_GRAMS = rf"(?P<grams>{_AMOUNT})(?:\s*{_UNITS})?"
_MASS_PATTERNS = tuple(re.compile(pattern) for pattern in (
    rf"{_TARGET}\s+было\s+не\s+{_WEIGHT}(?:\s*,\s*|\s+)а\s+{_GRAMS}",
    rf"(?:измени|поставь)\s+(?:(?:массу|вес)\s+)?{_TARGET}\s+на\s+{_GRAMS}",
    rf"(?:поправь|измени|уменьши|увеличь)\s+(?:(?:массу|вес)\s+)?{_TARGET}\s+до\s+{_GRAMS}",
    rf"{_TARGET}\s+было\s+{_GRAMS}",
    rf"(?:сделай\s+)?{_TARGET}(?:\s+[–—]\s+|\s*[:,]\s*|\s+){_GRAMS}",
))
_ADD = re.compile(r"(?:добавь|добавить|добавьте)\s+(.+)")
_REMOVE = re.compile(rf"(?:убери|удали|убрать|удалить|уберите|удалите)\s+({_NAME})")
_WORDS = re.compile(r"[a-zа-я0-9]+")
_ENDINGS = re.compile(r"(?<=[а-я]{2})(?:ами|ями|ом|ем|ой|ей|а|я|у|ю|е|ы|и|о|ь)$")
_ADJECTIVE = re.compile(
    r"([а-я]{3,}?)(?:ого|его|ому|ему|ыми|ими|ый|ий|ой|ая|яя|ое|ее|ую|юю|ые|ие|ых|их|ым|им|ом|ем|ей)"
)
_OTHER_COMMAND = re.compile(
    r"\b(?:добавь|добавить|добавьте|убери|убрать|уберите|удали|удалить|удалите|"
    r"измени|изменить|измените|поставь|поставить|поставьте|поправь|поправить|поправьте|"
    r"уменьши|уменьшить|уменьшите|увеличь|увеличить|увеличьте|сделай|сделать|сделайте|"
    r"замени|заменить|замените|убавь|убавить|убавьте|было|не|и|или|потом|затем)\b"
)
_ADDITION_SEPARATOR = re.compile(r"(?<![0-9])[.,]|[.,](?![0-9])|[;:!?]|\s[-–—]\s")
_QUANTITY = re.compile(rf"(?<![\w.,])([+\-−–—]?\s*{_AMOUNT})(?:\s*{_UNITS})?(?![\w.,%])")
_INCOMPLETE_TARGET = re.compile(r"\b(?:до|на|не|а)\Z")


@dataclass(frozen=True)
class Correction:
    kind: Literal["mass", "remove", "add"]
    target: str
    grams: float | None = None


def parse_mass(text: str) -> float:
    if not re.fullmatch(_AMOUNT, text.strip()):
        raise ValueError("Введите массу в граммах, например 125,5.")
    value = float(text.replace(",", "."))
    if not 0 < value <= MAX_GRAMS:
        raise ValueError("Масса должна быть больше нуля и не больше 100 000 г.")
    return value


def parse(text: str) -> Correction:
    normalized = " ".join(text.casefold().replace("ё", "е").strip(" \t\n.!?").split())
    if match := _ADD.fullmatch(normalized):
        target = match[1]
        quantities = _QUANTITY.findall(target)
        if (
            _OTHER_COMMAND.search(target) or _ADDITION_SEPARATOR.search(target)
            or len(quantities) > 1 or any(quantity.startswith(("-", "−", "–", "—")) for quantity in quantities)
        ):
            raise ValueError(HELP)
        return Correction("add", target)
    if (match := _REMOVE.fullmatch(normalized)) and not _OTHER_COMMAND.search(match[1]):
        return Correction("remove", match[1])
    for pattern in _MASS_PATTERNS:
        if (match := pattern.fullmatch(normalized)) and not _OTHER_COMMAND.search(match["target"]):
            target = match["target"]
            if not _INCOMPLETE_TARGET.search(target):
                return Correction("mass", target, parse_mass(match["grams"]))
    raise ValueError(HELP)


def _words(text: str) -> list[str]:
    return _WORDS.findall(text.casefold().replace("ё", "е"))


def _similar(first: str, second: str) -> bool:
    return first == second or _ENDINGS.sub("", first) == _ENDINGS.sub("", second)


def _adjective_forms(first: str, second: str) -> bool:
    left = _ADJECTIVE.fullmatch(first)
    right = _ADJECTIVE.fullmatch(second)
    return left is not None and right is not None and left[1] == right[1]


def _matches_name(query: list[str], name: list[str]) -> bool:
    pairs = list(zip(query, name, strict=True))
    matches = [_similar(first, second) for first, second in pairs]
    if all(matches):
        return True
    # Остальные слова могут отличаться окончаниями прилагательных, если хотя бы одно
    # слово уже сопоставилось по обычным правилам.
    return any(matches) and all(
        matched or _adjective_forms(first, second)
        for matched, (first, second) in zip(matches, pairs, strict=True)
    )


def candidates(items: list[Item], target: str) -> list[int]:
    query = _words(target)
    if not query:
        return []
    matches = []
    for index, item in enumerate(items):
        name = _words(item.name)
        if any(_matches_name(query, name[offset:offset + len(query)])
               for offset in range(len(name) - len(query) + 1)):
            matches.append(index)
    return matches


def apply(items: list[Item], item: Item, correction: Correction) -> list[Item]:
    if correction.kind == "remove":
        if len(items) == 1:
            raise ValueError("В блюде должен остаться хотя бы один продукт.")
        return remove_item(items, item.id)
    if correction.kind == "mass" and correction.grams is not None:
        changed = Item.model_validate({**item.model_dump(), "grams": correction.grams, "estimated": False})
        return replace_item(items, changed)
    raise ValueError(HELP)


def add(items: list[Item], estimate: Food) -> list[Item]:
    if len(estimate.items) != 1:
        raise ValueError(SINGLE_ADDITION)
    item = estimate.items[0]
    source = "ai" if item.source in ("manual", "legacy") else item.source
    item = item.model_copy(update={"id": str(uuid4()), "source": source})
    return add_item(items, item)
