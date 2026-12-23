"""Редактирование каталога из админки (этап 05): уровни, материалы, мини-челленджи, тексты бота.

Контракт: функции принимают сырые строки формы, валидируют их на сервере и возвращают результат либо бросают
`ValidationFailed(errors)` / `EditConflict`. Коммит — на вызывающем (при исключении вызывающий делает rollback).

Оптимистическая блокировка: форма несёт `updated_at` записи (ISO). Если запись изменилась с тех пор и присланные
значения отличаются от текущих — `EditConflict`; если совпадают (повторный сабмит) — успех без изменений.
`seed_snapshot` не трогаем: сид сам сохранит правку администратора.

Применение (demo-decisions «Изменения каталога»): тексты уровня действуют сразу (переносятся в снимки незакрытых
назначений), правила и частоты — только для новых назначений.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from string import Formatter
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    Assignment, BotText, ContentItem, DeletedContentItem, Direction, Level, MiniChallenge, TelegramUser,
)
from natrium.models.catalog import (
    CADENCES, CONTENT_ROLES, CONTENT_SOURCES, CONTENT_STATUSES, CONTENT_TOPICS, DIRECTIONS, REPORT_SCOPES,
)
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services.catalog import RETIRED_LEVEL_KEYS
from natrium.services.content_links import validate_url
from natrium.services.level_variants import (
    ALTERNATIVE_FIELDS,
    ALTERNATIVE_RULE,
    ALTERNATIVE_TEXT_FIELDS,
    VARIANT_OPTIONS,
    configured_alternative,
    has_standard_composition,
    supports_alternative,
)

TEXT_LIMIT = 4000
BOT_TEXT_LIMIT = 4096
DEFAULT_PAGE_SIZE = 50
OPEN_ASSIGNMENT_STATUSES = ("setup", "scheduled", "active", "deferred")
LEVEL_SNAPSHOT_TEXTS = ("title", "task_text", "checklist_template", "plan_b_text", "why_text", "prep_step_text")
# Плейсхолдер шаблона чек-листа ↔ параметр уровня, из которого он подставляется.
TEMPLATE_PLACEHOLDERS = {"wake_window": "wake_window_start", "bedtime": "bedtime"}
ALLOWED_HTML_TAGS = frozenset(
    "b strong i em u ins s strike del a code pre blockquote tg-spoiler tg-emoji span".split()
)
OTHER_TAG_ATTRS = frozenset({"class", "emoji-id", "expandable"})
HREF_SCHEMES = ("http", "https", "tg")
CONFLICT_MESSAGE = "Запись уже изменили, обнови страницу"
READINESS = ("all", "ready", "preparing")



class ValidationFailed(Exception):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class EditConflict(Exception):
    def __init__(self, message: str = CONFLICT_MESSAGE) -> None:
        super().__init__(message)
        self.message = message


class CatalogNotFound(LookupError):
    pass


@dataclass(frozen=True)
class EditResult:
    obj: Any  # обновлённая запись (Level / ContentItem / MiniChallenge / BotText)
    changed: bool  # False — нечего менять (повторный сабмит или те же значения)
    assignments_updated: int = 0  # только для уровней: сколько снимков назначений получили новый текст


# --- общие помощники ------------------------------------------------------------------------------------------

def _norm(value: str | None) -> str:
    return (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _raw(data: dict[str, Any], key: str, current: Any) -> str:
    """Значение поля формы; если поля нет вовсе — текущее значение записи (поле не редактируется)."""
    if key not in data or data[key] is None:
        if isinstance(current, list):
            return ", ".join(str(x) for x in current)
        return "" if current is None else str(current)
    return str(data[key])


def _text(
    errors: dict[str, str], key: str, raw: str, *, label: str, required: bool, limit: int = TEXT_LIMIT,
) -> str | None:
    value = _norm(raw)
    if not value:
        if required:
            errors[key] = f"{label}: заполни поле"
        return None
    if len(value) > limit:
        errors[key] = f"{label}: не больше {limit} символов (сейчас {len(value)})"
        return None
    return value


def _int(errors: dict[str, str], key: str, raw: str, *, label: str, low: int, high: int, required: bool = True):
    value = (raw or "").strip()
    if not value:
        if required:
            errors[key] = f"{label}: заполни поле"
        return None
    if not (value.isascii() and value.isdigit()) or len(value) > 6:
        errors[key] = f"{label}: нужно целое число от {low} до {high}"
        return None
    number = int(value)
    if not low <= number <= high:
        errors[key] = f"{label}: нужно число от {low} до {high}"
        return None
    return number


def _parse_stamp(expected: datetime | str | None) -> datetime | None:
    if isinstance(expected, datetime):
        return expected
    if isinstance(expected, str) and expected.strip():
        try:
            return datetime.fromisoformat(expected.strip())
        except ValueError:
            return None
    return None


def _is_stale(current: datetime, expected: datetime | str | None) -> bool:
    stamp = _parse_stamp(expected)
    if stamp is None:
        return True
    if stamp.tzinfo is None:
        return stamp != current.replace(tzinfo=None)
    return stamp != current


def _differences(obj: Any, cleaned: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cleaned.items() if getattr(obj, k) != v}


def _normalized_current(obj: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {f: (_norm(getattr(obj, f)) or None) if isinstance(getattr(obj, f), str) or getattr(obj, f) is None
            else getattr(obj, f) for f in fields}


async def _lock(session: AsyncSession, model: Any, key_column: Any, key: Any) -> Any:
    obj = await session.scalar(
        select(model).where(key_column == key).with_for_update().execution_options(populate_existing=True)
    )
    if obj is None:
        raise CatalogNotFound(f"Запись {key!r} не найдена")
    return obj


def _template_fields(template: str) -> list[str] | None:
    """Имена полей шаблона `{...}`; None — скобки некорректны или есть формат/преобразование/экранирование."""
    if "{{" in template or "}}" in template:
        return None
    try:
        parsed = list(Formatter().parse(template))
    except ValueError:
        return None
    names = []
    for _literal, name, spec, conversion in parsed:
        if name is None:
            continue
        if spec or conversion:
            return None
        names.append(name)
    return names


# --- уровни ---------------------------------------------------------------------------------------------------

LEVEL_TEXT_FIELDS = ("title", "task_text", "checklist_template", "why_text", "plan_b_text", "materials_text",
                     "prep_step_text")
LEVEL_FREQ_FIELDS = ("target_per_week", "min_start_per_week", "plan_b_target_per_week", "target_choices")
LEVEL_EDITABLE = LEVEL_TEXT_FIELDS + LEVEL_FREQ_FIELDS + ("difficulty",)
LEVEL_SCHEDULE_FIELDS = ("cadence", "report_scope")
DIFFICULTY_TITLES = {1: "Разминка", 2: "Рабочий вес", 3: "Тяжело", 4: "Зверски", 5: "Нереально"}
ALTERNATIVE_FORM_FIELDS = ("alt_enabled", *(f"alt_{field}" for field in ALTERNATIVE_FIELDS))
_LEVEL_LABELS = {
    "title": "Название", "task_text": "Задание", "checklist_template": "Строка чек-листа", "why_text": "Зачем",
    "plan_b_text": "План Б", "materials_text": "Материалы", "prep_step_text": "Подготовительный шаг",
    "target_per_week": "Цель в неделю", "min_start_per_week": "Минимум для старта",
    "plan_b_target_per_week": "Цель Плана Б", "target_choices": "Варианты цели", "difficulty": "Сложность",
}


def validate_level(level: Level, data: dict[str, Any]) -> dict[str, Any]:
    """Очищенные значения редактируемых полей уровня или ValidationFailed."""
    errors: dict[str, str] = {}
    out: dict[str, Any] = {}
    for key in LEVEL_TEXT_FIELDS:
        required = key in ("title", "task_text", "checklist_template", "why_text", "plan_b_text")
        limit = 128 if key == "title" else TEXT_LIMIT
        out[key] = _text(errors, key, _raw(data, key, getattr(level, key)), label=_LEVEL_LABELS[key],
                         required=required, limit=limit)
    template = out.get("checklist_template")
    if template and "checklist_template" not in errors:
        names = _template_fields(template)
        params = {p.get("key") for p in level.required_params or []}
        allowed = sorted(ph for ph, param in TEMPLATE_PLACEHOLDERS.items() if param in params)
        if names is None:
            errors["checklist_template"] = (
                "Строка чек-листа: фигурные скобки расставлены неверно (допустимы только {" + "}, {".join(
                    TEMPLATE_PLACEHOLDERS) + "} без формата и без двойных скобок)")
        else:
            bad = sorted({n for n in names if n not in allowed})
            if bad:
                hint = ("допустимые: " + ", ".join("{" + a + "}" for a in allowed)) if allowed else "у этого уровня нет подстановок"
                errors["checklist_template"] = (
                    "Строка чек-листа: неизвестная подстановка " + ", ".join("{" + b + "}" for b in bad) + f" ({hint})")
    target = _int(errors, "target_per_week", _raw(data, "target_per_week", level.target_per_week),
                  label=_LEVEL_LABELS["target_per_week"], low=1, high=7)
    out["target_per_week"] = target
    min_start = _int(errors, "min_start_per_week", _raw(data, "min_start_per_week", level.min_start_per_week),
                     label=_LEVEL_LABELS["min_start_per_week"], low=1, high=target or 7, required=False)
    out["min_start_per_week"] = min_start
    out["plan_b_target_per_week"] = _int(
        errors, "plan_b_target_per_week", _raw(data, "plan_b_target_per_week", level.plan_b_target_per_week),
        label=_LEVEL_LABELS["plan_b_target_per_week"], low=1, high=7, required=False)
    out["target_choices"] = _choices(errors, _raw(data, "target_choices", level.target_choices), target)
    out["difficulty"] = _int(errors, "difficulty", _raw(data, "difficulty", level.difficulty),
                             label=_LEVEL_LABELS["difficulty"], low=1, high=5)
    if can_edit_schedule(level):
        cadence = _raw(data, "cadence", level.cadence)
        scope = _raw(data, "report_scope", level.report_scope)
        if cadence not in CADENCES:
            errors["cadence"] = "Выбери ежедневный или недельный ритм"
        if scope not in REPORT_SCOPES or (cadence == "weekly" and scope == "night"):
            errors["report_scope"] = "Выбери допустимый период отчёта (для недельного задания — день)"
        if cadence == "daily" and out["target_choices"]:
            errors["target_choices"] = "Варианты цели задаются для недельного ритма"
        if target is not None and (out["plan_b_target_per_week"] or 0) > target:
            errors["plan_b_target_per_week"] = "Цель Плана Б не может превышать основную цель"
        out.update(cadence=cadence, report_scope=scope, day_mode="pick_days" if cadence == "weekly" else "any")
    if level.target_per_week == 3 and has_standard_composition(level.key, level.cadence, level.rules):
        if target != 3:
            errors["target_per_week"] = "Для состава «2 силовые + 1 другая» цель равна 3"
        if out["target_choices"]:
            errors["target_choices"] = "Для состава «2 силовые + 1 другая» цель фиксирована"
        if (out["plan_b_target_per_week"] or 0) > 3:
            errors["plan_b_target_per_week"] = "На Плане Б цель не может превышать 3"
        if min_start is not None:
            errors["min_start_per_week"] = "Для недельного задания снижение частоты задаётся Планом Б"
    elif has_standard_composition(level.key, level.cadence, level.rules):
        if target not in (4, 5):
            errors["target_per_week"] = "Для состава тренировок цель — 4 или 5"
        if any(value not in (4, 5) for value in out["target_choices"] or []):
            errors["target_choices"] = "Выбери цель 4 или 5 тренировок"
        if min_start is not None and min_start < 3:
            errors["min_start_per_week"] = "Минимум — 2 силовые и 1 дополнительная"
        if out["plan_b_target_per_week"] != 3:
            errors["plan_b_target_per_week"] = "На Плане Б 2 силовые и 1 дополнительная"
    if "alt_enabled" in data:
        alternative = _validate_alternative(level, data, errors)
        rules = dict(level.rules or {})
        if alternative is not None:
            rules[ALTERNATIVE_RULE] = alternative
        else:
            rules.pop(ALTERNATIVE_RULE, None)
        if rules != (level.rules or {}):
            out["rules"] = rules
    if errors:
        raise ValidationFailed(errors)
    return out


def _choices(
    errors: dict[str, str], raw: str, target: int | None, *, key: str = "target_choices",
) -> list[int] | None:
    label = _LEVEL_LABELS["target_choices"]
    parts = [p for p in re.split(r"[,\s;]+", (raw or "").strip()) if p]
    if not parts:
        return None
    values: set[int] = set()
    for part in parts:
        if not (part.isascii() and part.isdigit()) or len(part) > 6 or not 1 <= int(part) <= 7:
            errors[key] = f"{label}: целые числа от 1 до 7 через запятую, например «1, 2»"
            return None
        values.add(int(part))
    if len(values) < 2:
        errors[key] = f"{label}: нужно минимум два разных значения, например «1, 2»"
        return None
    choices = sorted(values)
    if target is not None and choices[0] != target:
        errors[key] = f"{label}: наименьший вариант должен совпадать с целью в неделю ({target})"
        return None
    return choices


def _validate_alternative(level: Level, data: dict[str, Any], errors: dict[str, str]) -> dict[str, Any] | None:
    enabled = data["alt_enabled"]
    if enabled == "0":
        return None
    if enabled != "1" or not supports_alternative(level):
        errors["alt_enabled"] = "Выбор задания доступен только на продвинутых уровнях"
        return None
    current = configured_alternative(level) or {}
    raw = {key: _raw(data, f"alt_{key}", current.get(key)) for key in ALTERNATIVE_FIELDS}
    # Задание и объяснение показываются вместе в карточке Telegram.
    alternative = {
        key: _text(errors, f"alt_{key}", raw[key], label=_LEVEL_LABELS[key],
                   required=True, limit=128 if key == "title" else 1000)
        for key in ALTERNATIVE_TEXT_FIELDS
    }
    template = alternative["checklist_template"]
    if template and _template_fields(template) != []:
        errors["alt_checklist_template"] = "Альтернативная строка чек-листа не поддерживает подстановки"
    cadence, scope = raw["cadence"], raw["report_scope"]
    if cadence not in CADENCES:
        errors["alt_cadence"] = "Выбери ежедневный или недельный ритм"
    if scope not in REPORT_SCOPES or (cadence == "weekly" and scope == "night"):
        errors["alt_report_scope"] = "Для недельной задачи выбери отчёт за день"
    target = _int(errors, "alt_target_per_week", raw["target_per_week"], label=_LEVEL_LABELS["target_per_week"],
                  low=1, high=7)
    min_start = _int(
        errors, "alt_min_start_per_week", raw["min_start_per_week"], label=_LEVEL_LABELS["min_start_per_week"],
        low=1, high=target or 7, required=False,
    )
    choices = _choices(errors, raw["target_choices"], target, key="alt_target_choices")
    if choices and cadence == "daily":
        errors["alt_target_choices"] = "Варианты цели задаются для недельного ритма"
    plan_b_target = _int(
        errors, "alt_plan_b_target_per_week", raw["plan_b_target_per_week"],
        label=_LEVEL_LABELS["plan_b_target_per_week"], low=1, high=target or 7, required=False,
    )
    return {
        **alternative, "cadence": cadence, "report_scope": scope, "target_per_week": target,
        "min_start_per_week": min_start, "target_choices": choices, "plan_b_target_per_week": plan_b_target,
    }


def can_edit_schedule(level: Level) -> bool:
    return ".custom_" in level.key


async def new_level_prototype(session: AsyncSession, direction: str) -> Level:
    position = await session.scalar(select(func.max(Level.position)).where(Level.direction_code == direction))
    return Level(
        key=f"{direction}.custom_", direction_code=direction, position=(position or 0) + 1,
        tier="advanced", cadence="daily", report_scope="day", day_mode="any",
        target_per_week=1, difficulty=1, required_params=[], rules={}, is_active=True,
    )


async def create_level(session: AsyncSession, direction: str, data: dict[str, Any], request_key: str) -> EditResult:
    if direction not in DIRECTIONS:
        raise ValidationFailed({"direction": "Выбери направление"})
    if not isinstance(request_key, str) or re.fullmatch(r"[0-9a-f]{32}", request_key) is None:
        raise ValidationFailed({"request_key": "Некорректный ключ формы добавления уровня"})
    await _lock(session, Direction, Direction.code, direction)
    level = await new_level_prototype(session, direction)
    level.key += request_key
    cleaned = validate_level(level, data)
    existing = await session.scalar(select(Level).where(Level.key == level.key))
    if existing is not None:
        # Повторная отправка формы не создаёт новый уровень и не перезаписывает существующий.
        if (not existing.is_active or _normalized_current(existing, tuple(cleaned)) != cleaned
                or existing.rules != cleaned.get("rules", {})):
            raise EditConflict("По этой форме уже создан уровень. Открой новую форму добавления.")
        return EditResult(existing, False)
    if not 1 <= level.position <= 32767:
        raise ValidationFailed({"position": "Достигнут предел числа уровней в направлении"})
    for key, value in cleaned.items():
        setattr(level, key, value)
    session.add(level)
    await session.flush()
    await session.refresh(level)
    return EditResult(level, True)


async def update_level(
    session: AsyncSession, level_id: int, data: dict[str, Any], expected_updated_at: datetime | str | None,
    *, direction: str | None = None,
) -> EditResult:
    level = await _lock(session, Level, Level.id, level_id)
    if not level.is_active or (direction is not None and level.direction_code != direction):
        raise CatalogNotFound("Уровень не найден в выбранном направлении.")
    cleaned = validate_level(level, data)
    current = _normalized_current(level, tuple(cleaned))
    changes = {k: v for k, v in cleaned.items() if current[k] != v}
    if _is_stale(level.updated_at, expected_updated_at) and changes:
        raise EditConflict()
    if not changes:
        return EditResult(level, False)
    old = {k: getattr(level, k) for k in changes}
    for key, value in changes.items():
        setattr(level, key, value)
    await session.flush()
    updated = await _propagate_texts(session, level, old, changes)
    await session.refresh(level)
    return EditResult(level, True, updated)


async def set_level_active(
    session: AsyncSession, level_id: int, direction: str, expected_updated_at: datetime | str | None,
    *, active: bool, confirmed: bool = True,
) -> EditResult:
    if direction not in DIRECTIONS:
        raise ValidationFailed({"direction": "Выбери направление"})
    await _lock(session, Direction, Direction.code, direction)
    level = await _lock(session, Level, Level.id, level_id)
    if level.direction_code != direction:
        raise CatalogNotFound("Уровень не найден в выбранном направлении.")
    if active and level.key in RETIRED_LEVEL_KEYS:
        raise EditConflict("Этот уровень снят с программы. Восстановление недоступно.")
    if _parse_stamp(expected_updated_at) is None:
        raise EditConflict()
    if level.is_active == active:
        return EditResult(level, False)
    if _is_stale(level.updated_at, expected_updated_at):
        raise EditConflict()
    if not active:
        count = await session.scalar(select(func.count()).select_from(Level).where(
            Level.direction_code == direction, Level.is_active.is_(True)))
        if count <= 1:
            raise EditConflict("Нельзя удалить последний активный уровень направления.")
        if not confirmed:
            return EditResult(level, False)
    level.is_active = active
    await session.flush()
    await session.refresh(level)
    return EditResult(level, True)


@dataclass(frozen=True)
class LevelReorderResult:
    levels: list[Level]
    changed: bool


def _reorder_id(raw: str, field: str) -> int:
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 10:
        raise ValidationFailed({field: "Некорректный номер уровня."})
    value = int(raw)
    if not 1 <= value <= 2147483647:
        raise ValidationFailed({field: "Некорректный номер уровня."})
    return value


async def reorder_levels(
    session: AsyncSession, level_id: str, direction: str, target_id: str, expected_order: str,
    expected_versions: str,
) -> LevelReorderResult:
    """Переставляет уровни по существующим активным позициям направления."""
    if direction not in DIRECTIONS:
        raise ValidationFailed({"direction": "Выбери направление."})
    source = _reorder_id(level_id, "level_id")
    target = _reorder_id(target_id, "target_id")
    # position — положительный SMALLINT, поэтому активных слотов не больше 32767.
    if len(expected_order) > 32767 * 11 or expected_order.count(",") >= 32767:
        raise ValidationFailed({"expected_order": "Слишком длинный список уровней."})
    expected = [_reorder_id(raw, "expected_order") for raw in expected_order.split(",")]
    if len(set(expected)) != len(expected):
        raise ValidationFailed({"expected_order": "В списке есть повторяющиеся уровни."})
    if not expected_versions or len(expected_versions) > 32767 * 40:
        raise ValidationFailed({"expected_versions": "Некорректные версии уровней."})
    versions = expected_versions.split(",")
    if len(versions) != len(expected) or any(_parse_stamp(version) is None for version in versions):
        raise ValidationFailed({"expected_versions": "Некорректные версии уровней."})

    await _lock(session, Direction, Direction.code, direction)
    stmt = select(Level).where(Level.direction_code == direction, Level.is_active.is_(True)).order_by(Level.position)
    levels = list((await session.scalars(stmt.with_for_update().execution_options(populate_existing=True))).all())
    current = [level.id for level in levels]
    if source not in current or target not in current:
        raise CatalogNotFound("Уровень не найден в выбранном направлении.")
    if expected != current or versions != [level.updated_at.isoformat() for level in levels]:
        raise EditConflict("Список уровней изменился, обнови страницу.")
    if source == target:
        return LevelReorderResult(levels, False)

    positions = [level.position for level in levels]
    old_index, target_index = current.index(source), current.index(target)
    levels.insert(target_index, levels.pop(old_index))
    for level, position in zip(levels, positions):
        if level.position != position:
            level.position = position
    # uq_levels_direction_position проверяется в конце транзакции (INITIALLY DEFERRED).
    await session.flush()
    levels = list((await session.scalars(stmt.execution_options(populate_existing=True))).all())
    return LevelReorderResult(levels, True)


async def count_levels_by_activity(session: AsyncSession, direction: str) -> tuple[int, int]:
    active_count, removed_count = (await session.execute(
        select(
            func.count().filter(Level.is_active.is_(True)),
            func.count().filter(Level.is_active.is_(False)),
        ).select_from(Level).where(Level.direction_code == direction)
    )).one()
    return active_count, removed_count


async def _propagate_texts(session: AsyncSession, level: Level, old: dict[str, Any], changes: dict[str, Any]) -> int:
    """Новые тексты — в снимки незакрытых назначений уровня (правила и частоты не переносим)."""
    fields = [f for f in LEVEL_SNAPSHOT_TEXTS if f in changes]
    if not fields or configured_alternative(level) or (old.get("rules") or {}).get(ALTERNATIVE_RULE):
        return 0
    updated = 0
    assignments = (await session.scalars(
        select(Assignment).where(Assignment.level_id == level.id, Assignment.status.in_(OPEN_ASSIGNMENT_STATUSES))
        .with_for_update().execution_options(populate_existing=True)
    )).all()
    for a in assignments:
        snap = dict(a.level_snapshot)
        if any(key in snap for key in (VARIANT_OPTIONS, "variant_key", "composition_version")):
            continue
        touched = False
        for f in fields:
            new = changes[f]
            if f in ("prep_step_text", "plan_b_text") and not (snap.get(f) and new):
                continue  # наличие шага / Плана Б у выданного задания не меняется
            if snap.get(f) != new:
                snap[f] = new
                touched = True
        if touched:
            a.level_snapshot = snap  # новый dict: JSONB на месте не мутируем
            updated += 1
    if updated:
        await session.flush()
    return updated


@dataclass(frozen=True)
class LevelRow:
    level: Level
    direction_title: str
    ready_items: int
    preparing_items: int
    active_assignments: int
    total_assignments: int

    @property
    def ready(self) -> bool:
        return self.preparing_items == 0

    @property
    def alternative_title(self) -> str | None:
        return (configured_alternative(self.level) or {}).get("title")


async def list_levels(
    session: AsyncSession, direction: str | None = None, readiness: str = "all", *, removed: bool = False,
) -> list[LevelRow]:
    if readiness not in READINESS:
        readiness = "all"
    stmt = select(Level, Direction.title).join(Direction, Direction.code == Level.direction_code)
    if direction in DIRECTIONS:
        stmt = stmt.where(Level.direction_code == direction, Level.is_active.is_(not removed))
    found = (await session.execute(
        stmt.order_by(Direction.position, Level.position).execution_options(populate_existing=True))).all()
    level_ids = [level.id for level, _ in found]
    if not level_ids:
        return []
    items = {(lid, status): n for lid, status, n in (await session.execute(
        select(ContentItem.level_id, ContentItem.status, func.count()).where(ContentItem.level_id.in_(level_ids))
        .group_by(ContentItem.level_id, ContentItem.status))).all()}
    assigned = {lid: (total, active) for lid, total, active in (await session.execute(
        select(Assignment.level_id, func.count(), func.count().filter(Assignment.status == "active"))
        .where(Assignment.level_id.in_(level_ids)).group_by(Assignment.level_id))).all()}
    rows = []
    for level, direction_title in found:
        total, active = assigned.get(level.id, (0, 0))
        row_ready, row_prep = items.get((level.id, "ready"), 0), items.get((level.id, "preparing"), 0)
        if readiness == "ready" and row_prep:
            continue
        if readiness == "preparing" and not row_prep:
            continue

        rows.append(LevelRow(level, direction_title, row_ready, row_prep, active, total))
    return rows


async def list_level_students(session: AsyncSession, level_ids: list[int]) -> dict[int, list[TelegramUser]]:
    students: dict[int, list[TelegramUser]] = {level_id: [] for level_id in level_ids}
    if level_ids:
        found = await session.execute(
            select(Assignment.level_id, TelegramUser).join(TelegramUser, TelegramUser.id == Assignment.user_id)
            .where(Assignment.level_id.in_(level_ids), Assignment.status == "active")
            .order_by(Assignment.level_id, TelegramUser.first_name, TelegramUser.last_name, TelegramUser.id)
        )
        for level_id, user in found:
            students[level_id].append(user)
    return students


async def list_level_materials(session: AsyncSession, level_ids: list[int]) -> dict[int, list[ContentItem]]:
    materials: dict[int, list[ContentItem]] = {level_id: [] for level_id in level_ids}
    if level_ids:
        found = await session.scalars(
            select(ContentItem).where(ContentItem.level_id.in_(level_ids))
            .order_by(ContentItem.position, ContentItem.id).execution_options(populate_existing=True)
        )
        for item in found:
            materials[item.level_id].append(item)
    return materials


# --- материалы ------------------------------------------------------------------------------------------------

CONTENT_PLACEMENT = ("level_id", "topic", "role", "source_type")
LEVEL_CONTENT_ROLES = ("why", "how", "deep")  # карточки задания; остальные роли — для библиотеки
LIBRARY_CONTENT_ROLES = ("library", "onboarding")
LIBRARY_TOPICS = ("nutrition", "sleep", "activity", "habits")
CUSTOM_CONTENT_PREFIX = "custom:"


async def _validate_placement(
    session: AsyncSession, item: ContentItem, data: dict[str, Any], errors: dict[str, str],
) -> dict[str, Any]:
    """Уровень, тема, роль и тип. Тему материала уровня задаёт направление этого уровня."""
    out: dict[str, Any] = {"level_id": None}
    raw_level = _raw(data, "level_id", item.level_id).strip()
    level = None
    if raw_level:
        if raw_level.isascii() and raw_level.isdigit() and len(raw_level) < 10:
            level = await session.get(Level, int(raw_level))
        if level is None or not (level.is_active or level.id == item.level_id):
            errors["level_id"] = "Уровень: выбери действующий уровень программы"
        else:
            out["level_id"] = level.id
    topic = level.direction_code if level is not None else _raw(data, "topic", item.topic).strip()
    if not raw_level and topic not in LIBRARY_TOPICS and (not topic or topic != item.topic):
        errors["topic"] = "Тема: выбери тему библиотеки"
    out["topic"] = topic
    role = _raw(data, "role", item.role).strip()
    allowed = LEVEL_CONTENT_ROLES if raw_level else LIBRARY_CONTENT_ROLES
    if role not in allowed:
        errors["role"] = ("Роль: для материала уровня выбери «Зачем», «Как» или «Глубже»" if raw_level
                          else "Роль: для материала без уровня выбери «Библиотека» или «Знакомство»")
    out["role"] = role
    source_type = _raw(data, "source_type", item.source_type).strip()
    if source_type not in CONTENT_SOURCES:
        errors["source_type"] = "Тип: выбери тип материала"
    out["source_type"] = source_type
    return out


async def _validate_content(session: AsyncSession, item: ContentItem, data: dict[str, Any]) -> dict[str, Any]:
    errors: dict[str, str] = {}
    cleaned: dict[str, Any] = {}
    # Форма без полей размещения меняет только содержание.
    if any(data.get(key) is not None for key in CONTENT_PLACEMENT):
        cleaned.update(await _validate_placement(session, item, data, errors))
    cleaned["title"] = _text(errors, "title", _raw(data, "title", item.title), label="Название", required=True,
                             limit=300)
    cleaned["body"] = _text(errors, "body", _raw(data, "body", item.body), label="Текст", required=False)
    try:
        cleaned["url"] = validate_url(_raw(data, "url", item.url), source_type=cleaned.get("source_type", item.source_type))
    except ValueError as exc:
        errors["url"] = str(exc)
        cleaned["url"] = None
    status = _raw(data, "status", item.status).strip()
    if status not in CONTENT_STATUSES:
        errors["status"] = "Статус: выбери «готов» или «готовится»"
    cleaned["status"] = status
    cleaned["position"] = _int(errors, "position", _raw(data, "position", item.position), label="Позиция",
                               low=0, high=999)
    if status == "ready" and "status" not in errors and not (cleaned["url"] or cleaned["body"]) \
            and "url" not in errors and "body" not in errors:
        errors["status"] = "Чтобы пометить материал готовым, добавь ссылку или текст"
    if errors:
        raise ValidationFailed(errors)
    return cleaned


async def create_content(session: AsyncSession, data: dict[str, Any], request_key: str) -> EditResult:
    """Новый материал. Пустая позиция — в конец списка уровня или темы."""
    if not isinstance(request_key, str) or re.fullmatch(r"[0-9a-f]{32}", request_key) is None:
        raise ValidationFailed({"request_key": "Некорректный ключ формы добавления материала"})
    draft = ContentItem(level_id=None, topic="", role="", source_type="", title="", body=None, url=None,
                        status="", position=0)
    data = {key: data.get(key) or "" for key in (*CONTENT_PLACEMENT, "title", "body", "url", "status", "position")}
    auto_position = not data["position"].strip()
    if auto_position:
        data["position"] = "0"
    cleaned = await _validate_content(session, draft, data)
    if auto_position:
        last = await session.scalar(select(func.max(ContentItem.position)).where(
            ContentItem.level_id.is_not_distinct_from(cleaned["level_id"]), ContentItem.topic == cleaned["topic"]))
        cleaned["position"] = min((last or 0) + 1, 999)
    key = CUSTOM_CONTENT_PREFIX + request_key
    item_id = await session.scalar(
        insert(ContentItem).values(key=key, **cleaned)
        .on_conflict_do_nothing(index_elements=[ContentItem.key]).returning(ContentItem.id))
    item = await session.scalar(
        select(ContentItem).where(ContentItem.key == key).execution_options(populate_existing=True))
    if item_id is None:
        # Повторная отправка формы не создаёт второй материал и не перезаписывает первый.
        if auto_position:
            cleaned.pop("position")
        if item is None or _normalized_current(item, tuple(cleaned)) != cleaned:
            raise EditConflict("По этой форме уже создан материал. Открой новую форму добавления.")
    return EditResult(item, item_id is not None)


async def delete_content(
    session: AsyncSession, item_id: int, expected_updated_at: datetime | str | None, *, confirmed: bool,
) -> EditResult:
    """Удаляет материал вместе с отметками об изучении. Ключ сида запоминаем, чтобы сид его не вернул."""
    item = await _lock(session, ContentItem, ContentItem.id, item_id)
    if _is_stale(item.updated_at, expected_updated_at):
        raise EditConflict()
    if not confirmed:
        return EditResult(item, False)
    if not item.key.startswith(CUSTOM_CONTENT_PREFIX):
        await session.execute(insert(DeletedContentItem).values(key=item.key).on_conflict_do_nothing())
    await session.delete(item)
    await session.flush()
    return EditResult(item, True)


async def update_content(
    session: AsyncSession, item_id: int, data: dict[str, Any], expected_updated_at: datetime | str | None,
) -> EditResult:
    item = await _lock(session, ContentItem, ContentItem.id, item_id)
    cleaned = await _validate_content(session, item, data)
    current = _normalized_current(item, tuple(cleaned))
    changes = {k: v for k, v in cleaned.items() if current[k] != v}
    if _is_stale(item.updated_at, expected_updated_at) and changes:
        raise EditConflict()
    if not changes:
        return EditResult(item, False)
    for key, value in changes.items():
        setattr(item, key, value)
    await session.flush()
    await session.refresh(item)
    return EditResult(item, True)


@dataclass(frozen=True)
class ContentRow:
    item: ContentItem
    level_key: str | None
    level_title: str | None
    direction_code: str | None
    level_position: int | None
    level_active: bool | None


@dataclass(frozen=True)
class ContentPage:
    rows: list[ContentRow]
    total: int
    page: int
    pages: int
    page_size: int


async def list_content(
    session: AsyncSession, topic: str | None = None, status: str | None = None, role: str | None = None,
    level_id: int | None = None, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
) -> ContentPage:
    stmt = select(
        ContentItem, Level.key, Level.title, Level.direction_code, Level.position, Level.is_active,
    ).outerjoin(Level, Level.id == ContentItem.level_id)
    if topic in CONTENT_TOPICS:
        stmt = stmt.where(ContentItem.topic == topic)
    if status in CONTENT_STATUSES:
        stmt = stmt.where(ContentItem.status == status)
    if role in CONTENT_ROLES:
        stmt = stmt.where(ContentItem.role == role)
    if level_id is not None:
        stmt = stmt.where(ContentItem.level_id == level_id)
    page_size = max(1, page_size)
    total = int(await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)
    found = (await session.execute(
        stmt.order_by(ContentItem.topic, ContentItem.level_id.nulls_first(), ContentItem.position, ContentItem.id)
        .limit(page_size).offset((page - 1) * page_size).execution_options(populate_existing=True))).all()
    return ContentPage([ContentRow(*row) for row in found], total, page, pages, page_size)


# --- мини-челленджи -------------------------------------------------------------------------------------------

async def list_challenges(session: AsyncSession) -> list[MiniChallenge]:
    return list((await session.scalars(
        select(MiniChallenge).where(MiniChallenge.position <= 26)
        .order_by(MiniChallenge.position).execution_options(populate_existing=True))).all())


async def update_challenge(
    session: AsyncSession, challenge_id: int, data: dict[str, Any], expected_updated_at: datetime | str | None,
) -> EditResult:
    """Редактируется только текст: позиция = номер недели, на неё завязаны отметки выполнения."""
    challenge = await _lock(session, MiniChallenge, MiniChallenge.id, challenge_id)
    errors: dict[str, str] = {}
    value = _text(errors, "text", _raw(data, "text", challenge.text), label="Текст", required=True, limit=1000)
    if errors:
        raise ValidationFailed(errors)
    changed = _norm(challenge.text) != value
    if changed and _is_stale(challenge.updated_at, expected_updated_at):
        raise EditConflict()
    if not changed:
        return EditResult(challenge, False)
    challenge.text = value
    await session.flush()
    await session.refresh(challenge)
    return EditResult(challenge, True)


# --- тексты бота ----------------------------------------------------------------------------------------------

_SEED_BODIES = {t["key"]: t["body"] for t in BOT_TEXTS}


def bot_text_placeholders(key: str, current_body: str) -> list[str]:
    """Допустимые плейсхолдеры ключа: из исходного текста сида, для ключа вне сида — из текущего тела."""
    names = _template_names(_SEED_BODIES.get(key, current_body))
    return sorted(set(names))


def _template_names(body: str) -> list[str]:
    try:
        return [n for _l, n, _s, _c in Formatter().parse(body) if n is not None]
    except ValueError:
        return []


class _HtmlChecker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.error: str | None = None

    def _fail(self, message: str) -> None:
        if self.error is None:
            self.error = message

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ALLOWED_HTML_TAGS:
            self._fail(f"тег <{tag}> не поддерживается Telegram")
            return
        if tag == "a":
            for name, value in attrs:
                if name != "href":
                    self._fail(f"у ссылки допустим только href, а не «{name}»")
                elif not value or not (value.startswith("{") or value.split(":", 1)[0].lower() in HREF_SCHEMES):
                    self._fail("ссылка должна начинаться с http://, https:// или tg://")
        else:
            for name, _value in attrs:
                if name not in OTHER_TAG_ATTRS:
                    self._fail(f"у тега <{tag}> нельзя использовать «{name}»")
        self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._fail(f"тег <{tag}/> нужно закрывать парным </{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack[-1] != tag:
            self._fail(f"тег </{tag}> закрыт не там или без открывающего")
        else:
            self.stack.pop()

    def handle_comment(self, data: str) -> None:
        self._fail("комментарии <!-- --> не поддерживаются")

    def handle_decl(self, decl: str) -> None:
        self._fail("служебные теги <! > не поддерживаются")

    def handle_pi(self, data: str) -> None:
        self._fail("служебные теги <? > не поддерживаются")


def validate_bot_html(body: str) -> str | None:
    """None — разметка допустима, иначе текст ошибки."""
    checker = _HtmlChecker()
    try:
        checker.feed(body)
        checker.close()
    except Exception:  # noqa: BLE001 — разбор HTML не должен ронять запрос
        return "не удалось разобрать разметку"
    if checker.error is None and checker.stack:
        checker._fail(f"тег <{checker.stack[-1]}> не закрыт")
    return checker.error


def validate_bot_text(key: str, current_body: str, body: str) -> str:
    errors: dict[str, str] = {}
    value = _text(errors, "body", body, label="Текст", required=True, limit=BOT_TEXT_LIMIT)
    if value is not None:
        try:
            names = [n for _l, n, _s, _c in Formatter().parse(value) if n is not None]
        except ValueError:
            errors["body"] = "Текст: фигурные скобки расставлены неверно (одиночная { или } — ошибка)"
        else:
            allowed = bot_text_placeholders(key, current_body)
            bad = sorted({n for n in names if n not in allowed})
            if bad:
                hint = ", ".join("{" + a + "}" for a in allowed) or "в этом тексте подстановок нет"
                errors["body"] = (
                    "Текст: неизвестная подстановка " + ", ".join("{" + b + "}" for b in bad) + f". Допустимые: {hint}")
        if "body" not in errors and (problem := validate_bot_html(value)):
            errors["body"] = f"Текст: {problem}"
    if errors:
        raise ValidationFailed(errors)
    assert value is not None
    return value


async def update_bot_text(
    session: AsyncSession, key: str, body: str, expected_updated_at: datetime | str | None,
) -> EditResult:
    text = await _lock(session, BotText, BotText.key, key)
    value = validate_bot_text(key, text.body, body)
    changed = _norm(text.body) != value
    if changed and _is_stale(text.updated_at, expected_updated_at):
        raise EditConflict()
    if not changed:
        return EditResult(text, False)
    text.body = value
    await session.flush()
    await session.refresh(text)
    return EditResult(text, True)


@dataclass(frozen=True)
class BotTextPage:
    rows: list[BotText]
    total: int
    page: int
    pages: int
    page_size: int
    prefixes: list[str] = field(default_factory=list)  # доступные префиксы ключей для фильтра


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def list_bot_texts(
    session: AsyncSession, q: str = "", prefix: str | None = None, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
) -> BotTextPage:
    stmt = select(BotText)
    q = (q or "").strip()
    if q:
        like = f"%{_like_escape(q)}%"
        stmt = stmt.where(or_(BotText.key.ilike(like, escape="\\"), BotText.description.ilike(like, escape="\\"),
                              BotText.body.ilike(like, escape="\\")))
    prefix = (prefix or "").strip()
    if prefix:
        stmt = stmt.where(func.split_part(BotText.key, ".", 1) == prefix)
    page_size = max(1, page_size)
    total = int(await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)
    rows = list((await session.scalars(
        stmt.order_by(BotText.key).limit(page_size).offset((page - 1) * page_size)
        .execution_options(populate_existing=True))).all())
    head = func.split_part(BotText.key, ".", 1).label("head")
    prefixes = list((await session.scalars(select(head).group_by(head).order_by(head))).all())
    return BotTextPage(rows, total, page, pages, page_size, prefixes)
