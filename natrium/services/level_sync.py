"""Связь каталога с выданными заданиями: кого и как затрагивает правка уровня.

Назначение хранит копию уровня (`Assignment.level_snapshot`). Копия догоняет каталог в два приёма:

* показ (тексты и сложность) — сразу: `sync_level` вызывают правка уровня в админке и загрузка сида;
* условия (ритм, частоты, правила, параметры) — с новой программной недели: `refresh_terms` вызывает
  прогрессия до того, как зафиксирует условия недели в `DirectionWeek`. Отложенного состояния нет.

Оба приёма сравнивают копию с текущим уровнем, а не с тем, что изменилось при правке. Снятые с программы уровни
и копии с другой `composition_version` не меняются. JSONB на месте не мутируем — всегда новый dict.
"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Level, ProgressOffer
from natrium.services.assignments import configure_snapshot, is_untouched_setup, level_snapshot
from natrium.services.level_variants import MAIN_VARIANT, VARIANT_OPTIONS

DISPLAY_FIELDS = (
    "title", "task_text", "checklist_template", "plan_b_text", "why_text", "prep_step_text", "difficulty",
)
TERM_FIELDS = (
    "cadence", "day_mode", "report_scope", "target_per_week", "target_choices", "min_start_per_week",
    "plan_b_target_per_week", "rules", "required_params",
)
# Плейсхолдер шаблона чек-листа ↔ параметр уровня, из которого он подставляется.
TEMPLATE_PLACEHOLDERS = {"wake_window": "wake_window_start", "bedtime": "bedtime"}
# Предложения, варианты которых зависят от границ частоты.
FREQUENCY_OFFERS = ("raise_frequency", "low_performance", "accelerated_failed")


@dataclass(frozen=True)
class LevelImpact:
    """Ученики, которых коснётся правка уровня."""

    active: int  # проходят уровень сейчас
    upcoming: int  # настраивают, ждут начала или отложили


async def level_impact(session: AsyncSession, level_id: int) -> LevelImpact:
    active, upcoming = (await session.execute(
        select(
            func.count(Assignment.user_id.distinct()).filter(Assignment.status == "active"),
            func.count(Assignment.user_id.distinct()).filter(
                Assignment.status.in_(("setup", "scheduled", "deferred"))),
        ).where(Assignment.level_id == level_id)
    )).one()
    return LevelImpact(active, upcoming)


# --- сравнение копии с уровнем ---------------------------------------------------------------------------------

def _source(level: Level, snap: dict[str, Any]) -> dict[str, Any] | None:
    """Свежий снимок той же ветки, что у назначения. None — ветки больше нет или состав другой версии."""
    fresh = level_snapshot(level)
    options = fresh.pop(VARIANT_OPTIONS, None)
    key = snap.get("variant_key")
    if key is not None:
        fresh = options.get(key) if options else (fresh if key == MAIN_VARIANT else None)
    elif options:
        fresh = options[MAIN_VARIANT]
    if fresh is None or fresh.get("composition_version") != snap.get("composition_version"):
        return None
    return fresh


def _apply_display(snap: dict[str, Any], source: dict[str, Any]) -> None:
    params = {p["key"] for p in snap.get("required_params") or []}
    for f in DISPLAY_FIELDS:
        value = source.get(f)
        if f in ("prep_step_text", "plan_b_text") and not (snap.get(f) and value):
            continue  # наличие шага / Плана Б у выданного задания не меняется
        if f == "checklist_template" and any(
            "{" + name + "}" in value and param not in params for name, param in TEMPLATE_PLACEHOLDERS.items()
        ):
            continue  # подстановку нечем заполнить
        if snap.get(f) != value:
            snap[f] = value


def _shown(snap: dict[str, Any]) -> tuple:
    """То, что видит ученик: поля показа самой копии и веток ещё не сделанного выбора."""
    options = snap.get(VARIANT_OPTIONS) or {}
    return tuple(snap.get(f) for f in DISPLAY_FIELDS), {k: _shown(v) for k, v in options.items()}


async def sync_level(session: AsyncSession, level: Level) -> int:
    """Приводит показ всех назначений уровня к каталогу; нетронутые карточки настройки пересобирает целиком.

    Возвращает число незакрытых назначений, у которых изменился показ. Повторный вызов ничего не меняет.
    """
    if not level.is_active:
        return 0
    assignments = (await session.scalars(
        select(Assignment).where(Assignment.level_id == level.id).order_by(Assignment.id)
        .with_for_update().execution_options(populate_existing=True)
    )).all()
    updated = 0
    for a in assignments:
        old = a.level_snapshot
        if is_untouched_setup(a):
            fresh = level_snapshot(level)
            if fresh == old:
                continue
            await configure_snapshot(session, a, fresh)
        else:
            source = _source(level, old)
            if source is None:
                continue
            snap = dict(old)
            _apply_display(snap, source)
            if snap == old:
                continue
            a.level_snapshot = snap
        updated += a.status != "closed" and _shown(old) != _shown(a.level_snapshot)
    await session.flush()
    return updated


# --- условия ---------------------------------------------------------------------------------------------------

def _next_snapshot(a: Assignment, level: Level) -> dict[str, Any] | None:
    """Копия с условиями из каталога или None, если условия не отличаются (или их нельзя переносить)."""
    old = a.level_snapshot
    source = _source(level, old) if level.is_active else None
    if source is None:
        return None
    # нового обязательного параметра у назначения нет: параметры, правила и шаблон остаются прежними
    missing = any(p.get("required") and p["key"] not in (a.params or {}) for p in source["required_params"] or [])
    fields = [f for f in TERM_FIELDS if not (missing and f in ("required_params", "rules"))]
    changes = {f: deepcopy(source.get(f)) for f in fields if old.get(f) != source.get(f)}
    if not changes:
        return None
    snap = {**old, **changes}
    if not missing:
        _apply_display(snap, source)
    return snap


def _bounds(snap: dict[str, Any]) -> tuple:
    return snap.get("target_per_week"), snap.get("target_choices"), snap.get("min_start_per_week")


def allowed_frequencies(a: Assignment) -> list[int]:
    """Частоты, на которые ученик может перейти по текущим условиям назначения."""
    snap = a.level_snapshot
    target = a.target_per_week or snap["target_per_week"]
    low = snap.get("min_start_per_week")
    if low is None:
        # недельные варианты цели без стартовой частоты: старые предложения меняли саму цель
        if snap["cadence"] == "weekly" and snap.get("target_choices"):
            return list(snap["target_choices"])
        return [target]
    return list(range(min(low, target), target + 1))


async def refresh_terms(session: AsyncSession, a: Assignment, level: Level) -> bool:
    """Переносит в активное назначение условия уровня и пересчитывает личные поля. True — условия изменились."""
    snap = _next_snapshot(a, level)
    if snap is None:
        return False
    old = a.level_snapshot
    a.level_snapshot = snap
    if _bounds(old) == _bounds(snap):
        return True

    old_target = a.target_per_week or old["target_per_week"]
    personal = a.personal_per_week or old_target
    choices = snap.get("target_choices")
    if not choices:
        target = snap["target_per_week"]
    elif old_target in choices:
        target = old_target
    else:
        target = min(choices, key=lambda value: (abs(value - old_target), value))
    low = min(snap.get("min_start_per_week") or target, target)

    def fit(value: int) -> int:
        """Полная цель остаётся полной, сниженная частота — в новых границах."""
        return target if value >= old_target else min(max(value, low), target)

    a.target_per_week, a.personal_per_week = target, fit(personal)
    if pending := a.pending_terms:
        pending = dict(pending)
        if "personal_per_week" in pending:
            pending["personal_per_week"] = fit(pending["personal_per_week"])
        if "target_per_week" in pending:
            pending["target_per_week"] = target
        a.pending_terms = pending
    await session.execute(
        update(ProgressOffer)
        .where(ProgressOffer.assignment_id == a.id, ProgressOffer.status == "open",
               ProgressOffer.kind.in_(FREQUENCY_OFFERS))
        .values(status="expired")
    )
    return True


async def count_outdated_terms(session: AsyncSession, level: Level) -> int:
    """Сколько активных назначений получат новые условия с новой программной недели."""
    assignments = (await session.scalars(
        select(Assignment).where(Assignment.level_id == level.id, Assignment.status == "active")
        .execution_options(populate_existing=True)
    )).all()
    return sum(_next_snapshot(a, level) is not None for a in assignments)
