"""Назначения: снимок уровня, настройка карточки (частота, дни, параметры, подготовительный шаг), активация.

Функции — сервисный слой без Telegram; хендлеры онбординга и настроек (этап 02, фаза B) только вызывают их.
Коммит — на вызывающем. Любая функция настройки сначала проверяет статус `setup` и шаг карточки.

Шаги карточки (`setup_step`): variant → frequency → days → params → prep → done; `done` — можно активировать.
  * ежедневный уровень: frequency (своя частота min_start…цель; без min_start пропускается), days;
  * недельный с target_choices: сначала выбор цели, затем стартовой частоты при наличии min_start;
  * «Уже делаю это»: частота = выбранная цель, шаг выбора стартовой частоты пропускается.
    Событие already_doing пишется при активации.
"""

import html
from copy import deepcopy
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime, time
from typing import Any

from sqlalchemy import Select, exists, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Direction, Level, UserEvent, UserProfile
from natrium.services.events import record_event
from natrium.services.level_variants import (
    ALTERNATIVE_RULE,
    ALTERNATIVE_VARIANT,
    MAIN_VARIANT,
    VARIANT_OPTIONS,
    configured_alternative,
    has_standard_composition,
)
from natrium.services.schedule import format_time

SNAPSHOT_FIELDS = (
    "key", "title", "difficulty", "task_text", "checklist_template", "cadence", "target_per_week", "target_choices",
    "min_start_per_week", "day_mode", "report_scope", "plan_b_text", "plan_b_target_per_week",
    "why_text", "prep_step_text", "required_params", "rules",
)
PARAM_PROFILE_FIELDS = {"wake_window_start": "wake_window_start", "bedtime": "bedtime"}
WEEKDAY_FULL_ACC = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье")
WEEKDAY_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


class AssignmentError(ValueError):
    """Нарушение правил настройки; code — машинный признак для хендлера."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def level_snapshot(level: Level) -> dict[str, Any]:
    snap = deepcopy({f: getattr(level, f) for f in SNAPSHOT_FIELDS})
    if snap["rules"] is not None:
        snap["rules"].pop(ALTERNATIVE_RULE, None)
    if has_standard_composition(level.key, level.cadence, snap["rules"]):
        snap["composition_version"] = 1 if snap["target_per_week"] == 3 else 2
    if alternative := configured_alternative(level):
        base = deepcopy(snap)
        branch = {
            **base, **deepcopy(alternative),
            "day_mode": "pick_days" if alternative["cadence"] == "weekly" else "any",
            "required_params": [], "prep_step_text": None,
            "rules": {"track": f"{level.key}:alternative"},
        }
        branch.pop("composition_version", None)
        snap[VARIANT_OPTIONS] = {MAIN_VARIANT: base, ALTERNATIVE_VARIANT: branch}
    return snap


async def first_levels(session: AsyncSession, *, direction: str | None = None) -> list[Level]:
    """Первый активный уровень каждого направления, в порядке направлений."""
    first = (
        select(Level.direction_code, func.min(Level.position).label("position"))
        .where(Level.is_active.is_(True))
        .group_by(Level.direction_code)
    )
    if direction is not None:
        first = first.where(Level.direction_code == direction)
    first = first.subquery()
    stmt = (
        select(Level)
        .join(first, (Level.direction_code == first.c.direction_code) & (Level.position == first.c.position))
        .join(Direction, Direction.code == Level.direction_code)
        .order_by(Direction.position)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def lock_catalog_direction(session: AsyncSession, direction: str) -> None:
    """Согласовать выбор с удалением/восстановлением каталога до конца транзакции."""
    # Админка блокирует направление перед Level; блокировка самого Level здесь
    # конфликтовала бы с обновлением текстов, которое сначала блокирует Level, затем Assignment.
    await session.scalar(
        select(Direction.code).where(Direction.code == direction).with_for_update(read=True)
    )


async def _active_level_for_setup(session: AsyncSession, level: Level) -> Level:
    current = await session.scalar(
        select(Level).where(Level.id == level.id, Level.is_active.is_(True))
        .execution_options(populate_existing=True)
    )
    if current is None:
        raise AssignmentError("not_found", "Уровень снят с программы")
    return current


def level_track(snapshot: dict[str, Any]) -> str:
    """Тема уровня: версии одного задания (прогулка 20 → 30) имеют общий track. Без track — ключ уровня."""
    return (snapshot.get("rules") or {}).get("track") or snapshot["key"]


def setup_hints(snapshot: dict[str, Any]) -> list[str]:
    """Подсказки каталога перед выбором частоты и дней."""
    rules = snapshot.get("rules") or {}
    hints = []
    if rules.get("can_split_min_minutes"):
        hints.append(f"Прогулку можно собирать частями от {rules['can_split_min_minutes']} минут.")
    hints.extend(rules[key] for key in ("weekly_hint", "trend_note", "medical_warning") if rules.get(key))
    if snapshot.get("cadence") == "weekly" and not rules.get("weekly_hint"):
        hints.append("Выбери дни, но можно выполнить задание и отметить его в другой день.")
    return hints


def week_target(a: Assignment) -> int:
    """Действующая цель недели: на Плане Б — его частота (если задана), иначе своя частота / цель / снимок."""
    snap = a.level_snapshot
    if a.plan_b and snap.get("plan_b_target_per_week"):
        return snap["plan_b_target_per_week"]
    return a.personal_per_week or a.target_per_week or snap["target_per_week"]


def _fmt_param(value: time) -> str:
    return value.strftime("%H:%M")


def _parse_param(raw: str | None) -> time | None:
    if not raw:
        return None
    hh, mm = raw.split(":")
    return time(int(hh), int(mm))


def _param_keys(snap: dict[str, Any], *, required_only: bool) -> list[str]:
    return [p["key"] for p in snap["required_params"] if p.get("required") or not required_only]


def missing_required_params(a: Assignment) -> list[dict[str, Any]]:
    return [p for p in a.level_snapshot["required_params"] if p.get("required") and p["key"] not in (a.params or {})]


def _initial_step(a: Assignment) -> str:
    snap = a.level_snapshot
    if a.target_per_week is None:
        return "frequency"
    lo = snap["min_start_per_week"]
    return "frequency" if lo is not None and lo < a.target_per_week else "days"


async def _configure_from_snapshot(session: AsyncSession, a: Assignment) -> None:
    snap = a.level_snapshot
    a.target_per_week = None if snap["target_choices"] else snap["target_per_week"]
    low = snap["min_start_per_week"]
    lower_start = low is not None and low < snap["target_per_week"]
    a.personal_per_week = None if lower_start else a.target_per_week
    a.planned_weekdays = []
    params: dict[str, str] = {}
    profile = await session.get(UserProfile, a.user_id)
    if profile is not None:
        for key in _param_keys(snap, required_only=False):
            attr = PARAM_PROFILE_FIELDS.get(key)
            value = getattr(profile, attr) if attr else None
            if value is not None:
                params[key] = _fmt_param(value)

    a.params = params
    a.setup_step = _initial_step(a)


def is_untouched_setup(a: Assignment) -> bool:
    """Ученик ещё ничего не выбирал в карточке: начальный шаг, значения — те, что подставила настройка."""
    if a.status != "setup":
        return False
    if a.setup_step == "variant":
        return True
    snap = a.level_snapshot
    if "variant_key" in snap or a.already_doing or a.planned_weekdays or a.setup_step != _initial_step(a):
        return False
    target = None if snap["target_choices"] else snap["target_per_week"]
    low = snap["min_start_per_week"]
    personal = None if low is not None and low < snap["target_per_week"] else target
    return a.target_per_week == target and a.personal_per_week == personal


async def configure_snapshot(session: AsyncSession, a: Assignment, snap: dict[str, Any]) -> None:
    """Начальное состояние карточки по снимку: выбор варианта или настройка с первого шага."""
    a.level_snapshot = snap
    if VARIANT_OPTIONS in snap:
        a.setup_step = "variant"
        a.target_per_week = a.personal_per_week = None
        a.params = {}
        a.planned_weekdays = []
    else:
        await _configure_from_snapshot(session, a)


async def _new_setup(session: AsyncSession, user_id: int, level: Level) -> Assignment:
    """Новое назначение setup со снимком уровня (без проверок направления)."""
    a = Assignment(
        user_id=user_id, direction_code=level.direction_code, level_id=level.id,
        status="setup", already_doing=False, plan_b=False, starts_program_week=1,
    )
    await configure_snapshot(session, a, level_snapshot(level))
    session.add(a)
    await session.flush()
    return a


async def choose_variant(session: AsyncSession, a: Assignment, key: str) -> Assignment:
    """Однократный выбор из вариантов, выданных в снимке при создании назначения."""
    _require_step(a, "variant")
    options = a.level_snapshot.get(VARIANT_OPTIONS, {})
    if key not in options:
        raise AssignmentError("bad_value", "Недопустимый вариант задания")
    a.level_snapshot = {**deepcopy(options[key]), "variant_key": key}
    await _configure_from_snapshot(session, a)
    await session.flush()
    return a


async def create_setup_assignment(session: AsyncSession, user_id: int, level: Level) -> Assignment:
    """Назначение в статусе setup со снимком уровня. Повтор для того же уровня возвращает то же назначение."""
    await lock_catalog_direction(session, level.direction_code)
    busy = await session.scalar(
        select(Assignment.id).where(
            Assignment.user_id == user_id, Assignment.direction_code == level.direction_code,
            Assignment.status == "active",
        )
    )
    if busy is not None:
        raise AssignmentError("direction_busy", "В направлении уже есть активное задание")
    existing = await session.scalar(
        select(Assignment)
        .where(Assignment.user_id == user_id, Assignment.direction_code == level.direction_code,
               Assignment.status.in_(("setup", "scheduled")))
        .with_for_update()
    )
    if existing is not None:
        if existing.level_id == level.id and existing.status == "setup":
            return existing
        if existing.status != "setup":
            raise AssignmentError("direction_busy", "В направлении уже есть назначение со следующей недели")
    level = await _active_level_for_setup(session, level)
    if existing is not None:
        await session.delete(existing)
        await session.flush()
    return await _new_setup(session, user_id, level)


async def create_next_assignment(session: AsyncSession, user_id: int, level: Level) -> Assignment:
    """Карточка нового уровня после чек-поинта: пока она не завершена, прежнее задание остаётся активным.

    Идемпотентно: если в направлении уже есть setup/scheduled этого же уровня, возвращается оно.
    """
    await lock_catalog_direction(session, level.direction_code)
    existing = await session.scalar(
        select(Assignment)
        .where(Assignment.user_id == user_id, Assignment.direction_code == level.direction_code,
               Assignment.status.in_(("setup", "scheduled")))
        .with_for_update()
    )
    if existing is not None:
        if existing.level_id == level.id:
            return existing
        raise AssignmentError("direction_busy", "В направлении уже есть ожидающее назначение")
    return await _new_setup(session, user_id, await _active_level_for_setup(session, level))


async def get_owned_setup(session: AsyncSession, user_id: int, assignment_id: int, *, lock: bool = True) -> Assignment:
    """Назначение в статусе setup этого пользователя (иначе AssignmentError('not_found'))."""
    stmt = select(Assignment).where(Assignment.id == assignment_id, Assignment.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    a = await session.scalar(stmt)
    if a is None or a.status != "setup":
        raise AssignmentError("not_found", "Назначение не найдено")
    return a


def _require_step(a: Assignment, *steps: str) -> None:
    if a.status != "setup":
        raise AssignmentError("not_setup")
    if a.setup_step not in steps:
        raise AssignmentError("wrong_step", f"Шаг {a.setup_step}, ожидался {'/'.join(steps)}")


def frequency_options(a: Assignment) -> list[int]:
    """Допустимые значения на шаге frequency (кнопки карточки)."""
    snap = a.level_snapshot
    if a.target_per_week is None:
        return list(snap["target_choices"] or [snap["target_per_week"]])
    target = a.target_per_week
    lo = snap["min_start_per_week"] or target
    return list(range(lo, target + 1))


async def choose_frequency(session: AsyncSession, a: Assignment, value: int) -> Assignment:
    """Выбор цели уровня, затем стартовой частоты, если она может быть ниже цели."""
    _require_step(a, "frequency")
    if value not in frequency_options(a):
        raise AssignmentError("bad_value", "Недопустимая частота")
    if a.target_per_week is None:
        a.target_per_week = value
        if not a.already_doing and (a.level_snapshot.get("min_start_per_week") or value) < value:
            await session.flush()
            return a
    if a.already_doing and value != a.target_per_week:
        raise AssignmentError("wrong_step", "Для «Уже делаю это» частота равна цели")
    a.personal_per_week = value
    a.setup_step = "days"
    await session.flush()
    return a


async def mark_already_doing(session: AsyncSession, a: Assignment) -> Assignment:
    """Ускоренный путь на выбранной цели (при нескольких целях сначала выбирается цель)."""
    _require_step(a, "frequency", "days")
    a.already_doing = True
    if (a.target_per_week is None and "variant_key" in a.level_snapshot
            and a.level_snapshot.get("min_start_per_week") is None):
        a.target_per_week = a.level_snapshot["target_per_week"]
    if a.target_per_week is not None:
        a.personal_per_week = a.target_per_week
        a.setup_step = "days"
    await session.flush()
    return a


async def toggle_day(session: AsyncSession, a: Assignment, weekday: int) -> Assignment:
    _require_step(a, "days")
    if not 0 <= weekday <= 6:
        raise AssignmentError("bad_value")
    days = set(a.planned_weekdays or [])
    days.symmetric_difference_update({weekday})
    a.planned_weekdays = sorted(days)
    await session.flush()
    return a


def can_select_all_days(a: Assignment) -> bool:
    return a.level_snapshot["cadence"] == "daily" or (
        a.level_snapshot["cadence"] == "weekly" and week_target(a) == 7
    )


async def toggle_all_days(session: AsyncSession, a: Assignment) -> Assignment:
    """«Все дни» — переключатель: выбирает всю неделю, а если она уже выбрана, снимает все дни."""
    _require_step(a, "days")
    if not can_select_all_days(a):
        raise AssignmentError("not_exact", "Выбрано неподходящее число дней")
    a.planned_weekdays = [] if len(a.planned_weekdays or []) == 7 else list(range(7))
    await session.flush()
    return a


def days_error(a: Assignment) -> str | None:
    """None — набор дней подходит; иначе код ошибки: too_few (меньше частоты) / not_exact (недельное)."""
    days = a.planned_weekdays or []
    need = week_target(a)
    if a.level_snapshot["cadence"] == "weekly":
        return None if len(days) == need else "not_exact"
    return None if len(days) >= need else "too_few"


async def confirm_days(session: AsyncSession, a: Assignment) -> Assignment:
    """«Готово» на шаге дней: ежедневное — не меньше дней, чем своя частота; недельное — ровно цель."""
    _require_step(a, "days")
    if (err := days_error(a)) is not None:
        raise AssignmentError(err, "Выбрано неподходящее число дней")
    a.setup_step = _step_after_params(a)
    await session.flush()
    return a


def _step_after_params(a: Assignment) -> str:
    if missing_required_params(a):
        return "params"
    return "prep" if a.level_snapshot.get("prep_step_text") else "done"


async def set_param(session: AsyncSession, a: Assignment, key: str, value: time) -> Assignment:
    """Параметр уровня (время). wake_window_start и bedtime дублируются в профиль."""
    _require_step(a, "params")
    if key not in _param_keys(a.level_snapshot, required_only=False):
        raise AssignmentError("bad_param", "Неизвестный параметр")
    a.params = {**(a.params or {}), key: _fmt_param(value)}
    field = PARAM_PROFILE_FIELDS.get(key)
    if field is not None:
        profile = await session.get(UserProfile, a.user_id)
        if profile is not None:
            setattr(profile, field, value)
    a.setup_step = _step_after_params(a)
    await session.flush()
    return a


async def answer_prep_step(session: AsyncSession, a: Assignment, *, done: bool, now: datetime) -> Assignment:
    """«Сделано» (событие prep_step_done и +20 очков) или «Пропустить» — идём дальше."""
    _require_step(a, "prep")
    if done:
        a.prep_step_done_at = now
        await record_event(
            session, user_id=a.user_id, kind="prep_step_done", event_key=f"prep_step_done:{a.id}",
            occurred_at=now, assignment_id=a.id, payload={"direction": a.direction_code},
        )
        from natrium.services.rewards import award_prep_step  # поздний импорт: rewards использует этот модуль

        await award_prep_step(session, a, now)
    a.setup_step = "done"
    await session.flush()
    return a


def _current_prep_assignments(user_id: int, week: int) -> Select[tuple[Assignment]]:
    maintenance = exists().where(
        UserEvent.user_id == user_id,
        UserEvent.kind == "direction_completed",
        UserEvent.event_key == literal(f"direction_completed:{user_id}:") + Assignment.direction_code,
    ).correlate(Assignment)
    return select(Assignment).where(
        Assignment.user_id == user_id, Assignment.status == "active",
        Assignment.starts_program_week <= week, ~maintenance,
    ).execution_options(populate_existing=True)


async def current_prep_assignments(session: AsyncSession, user_id: int, week: int) -> list[Assignment]:
    stmt = _current_prep_assignments(user_id, week).join(
        Direction, Direction.code == Assignment.direction_code,
    ).order_by(Direction.position)
    return [a for a in await session.scalars(stmt) if (a.level_snapshot.get("prep_step_text") or "").strip()]


async def complete_prep_later(session: AsyncSession, user_id: int, assignment_id: int, now: datetime) -> str:
    """Отметка текущего подготовительного задания: ok | already | unavailable. +20 очков один раз."""
    from natrium.services.stats import display_week  # поздний импорт: stats → path → assignments

    week = await display_week(session, user_id)
    a = await session.scalar(
        _current_prep_assignments(user_id, week).where(Assignment.id == assignment_id).with_for_update()
    )
    if a is None or not (a.level_snapshot.get("prep_step_text") or "").strip():
        return "unavailable"
    if a.prep_step_done_at is not None:
        return "already"
    a.prep_step_done_at = now
    await record_event(
        session, user_id=user_id, kind="prep_step_done", event_key=f"prep_step_done:{a.id}",
        occurred_at=now, assignment_id=a.id, payload={"direction": a.direction_code},
    )
    from natrium.services.rewards import award_prep_step  # поздний импорт: rewards использует этот модуль

    await award_prep_step(session, a, now)
    await session.flush()
    return "ok"


async def activate_assignment(
    session: AsyncSession, a: Assignment, *, now: datetime, starts_program_week: int = 1
) -> Assignment:
    """setup → active (шаг done). Строки идут в чек-лист с программной недели starts_program_week."""
    _require_step(a, "done")
    busy = await session.scalar(
        select(Assignment.id).where(
            Assignment.user_id == a.user_id, Assignment.direction_code == a.direction_code,
            Assignment.status == "active",
        )
    )
    if busy is not None:
        raise AssignmentError("direction_busy", "В направлении уже есть активное задание")
    a.status = "active"
    a.activated_at = now
    a.accelerated = a.already_doing
    a.starts_program_week = starts_program_week
    await session.flush()
    payload = {"direction": a.direction_code, "level_key": a.level_snapshot["key"]}
    await record_event(
        session, user_id=a.user_id, kind="assignment_activated", event_key=f"assignment_activated:{a.id}",
        occurred_at=now, assignment_id=a.id, payload=payload,
    )
    if a.already_doing:
        await record_event(
            session, user_id=a.user_id, kind="already_doing", event_key=f"already_doing:{a.id}",
            occurred_at=now, assignment_id=a.id, payload=payload,
        )
    await announce_unlocked(session, a, now)
    return a


async def announce_unlocked(session: AsyncSession, a: Assignment, now: datetime) -> None:
    """Что открывает активация уровня помимо самого задания."""
    from natrium.services import food_journal  # поздний импорт: food_journal использует этот модуль

    if a.level_snapshot["key"] == food_journal.LEVEL_KEY:
        await food_journal.announce_open(session, a.user_id, now)


@dataclass
class FinishResult:
    """Итог завершения карточки: `activated` (онбординг) или `scheduled` (новый уровень со следующей недели)."""

    status: str
    starts_program_week: int
    redraw_checklist_ids: list[int] = dc_field(default_factory=list)
    applied_now: bool = False  # новое задание уже в текущем чек-листе (неделя была начата)


async def finish_card(session: AsyncSession, a: Assignment, *, now: datetime) -> FinishResult | None:
    """Карточка дошла до шага done: во время онбординга — активация, после него — постановка на неделю E.

    None — карточка ещё не завершена. Хендлер перерисовывает чек-листы из redraw_checklist_ids после commit.
    """
    if a.status != "setup" or a.setup_step != "done":
        return None
    profile = await session.get(UserProfile, a.user_id)
    if profile is not None and profile.onboarding_completed_at is not None:
        from natrium.services.progression import schedule_assignment  # поздний импорт: цикл services

        scheduled = await schedule_assignment(session, a, now=now)
        return FinishResult(
            "scheduled", scheduled.starts_program_week, scheduled.redraw_checklist_ids, scheduled.applied_now
        )
    await activate_assignment(session, a, now=now)
    return FinishResult("activated", a.starts_program_week)


async def finish_if_ready(session: AsyncSession, a: Assignment, *, now: datetime) -> bool:
    """Завершает карточку, если она дошла до шага done (подробности — finish_card)."""
    return await finish_card(session, a, now=now) is not None


async def active_assignments(session: AsyncSession, user_id: int) -> list[Assignment]:
    stmt = (
        select(Assignment)
        .join(Direction, Direction.code == Assignment.direction_code)
        .where(Assignment.user_id == user_id, Assignment.status == "active")
        .order_by(Direction.position)
    )
    return list((await session.scalars(stmt)).all())


# --- формулировки строки чек-листа -------------------------------------------------------------

def wake_window_text(start: time, minutes: int) -> str:
    """«7:00–9:00»."""
    total = (start.hour * 60 + start.minute + minutes) % (24 * 60)
    return f"{format_time(start)}–{format_time(time(total // 60, total % 60))}"


def weekdays_phrase(days: list[int]) -> str:
    """«в субботу» для одного дня, «во вт и сб» — для нескольких."""
    days = sorted(days)
    if not days:
        return ""
    if len(days) == 1:
        return WEEKDAY_FULL_ACC[days[0]]
    names = [WEEKDAY_SHORT[d] for d in days]
    prep = "во" if days[0] in (1, 6) else "в"
    return f"{prep} {', '.join(names[:-1])} и {names[-1]}"


def render_line_text(snapshot: dict[str, Any], params: dict[str, str], *, plan_b: bool = False, per_week: int | None = None) -> str:
    """Формулировка задания из шаблона: подставляет {wake_window} и {bedtime}, текст каталога экранирован."""
    if snapshot.get("composition_version") == 2 and per_week is not None:
        other = per_week - 2
        label = "дополнительная" if other == 1 else "дополнительные"
        return f"Тренировки: 2 силовые + {other} {label} в неделю" + (" · План Б" if plan_b else "")
    text = html.escape(snapshot["checklist_template"], quote=False)
    wake_template = "{wake_window}" in text
    rules = snapshot.get("rules") or {}
    start = _parse_param((params or {}).get("wake_window_start"))
    minutes = rules.get("wake_window_minutes")
    if plan_b:
        minutes = rules.get("plan_b_wake_window_minutes", minutes)
    if start is not None and minutes:
        window = wake_window_text(start, int(minutes))
    else:
        window = "—"
    bedtime = _parse_param((params or {}).get("bedtime"))
    text = text.replace("{wake_window}", window).replace("{bedtime}", format_time(bedtime) if bedtime else "—")
    plan_b_text = snapshot.get("plan_b_text")
    if plan_b and rules.get("plan_b_bedtime_tolerance_minutes") and rules.get("bedtime_tolerance_minutes"):
        text = text.replace(
            f"±{rules['bedtime_tolerance_minutes']} минут",
            f"±{rules['plan_b_bedtime_tolerance_minutes']} минут",
        )
    if plan_b and plan_b_text and not (wake_template and rules.get("plan_b_wake_window_minutes")):
        text = f"{text} · План Б: {html.escape(plan_b_text, quote=False)}"
    return text
