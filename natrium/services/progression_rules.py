"""Правила личной недели (этап 03): чистые функции без БД и без Telegram.

Вход — условия направления на неделе и число выполнений, выход — итог недели: успех, счётчики подряд,
исход (`outcome`) и предложение пользователю. Серии берутся из ПОСЛЕДНЕЙ закрытой недели того же назначения
(не обязательно предыдущей: так восстанавливается прогресс отложенного задания), но обнуляются, если у той
недели другая частота или другой режим (основное / План Б).

Исходы: holding · plan_b · checkpoint · accelerated_failed · raise_frequency · low_performance · success · fail ·
excused.

Дни, выпавшие из-за сбоя, уменьшают цель: успех и «низкая» неделя считаются по min(per_week, days), а право на
чек-поинт и предлагаемые частоты — по обычной per_week. Если дней не осталось и per_week не набрана, неделя
нейтральная (excused): success = None, серии сохраняются, предложений нет.
"""

from dataclasses import dataclass, field
from typing import Any

OUTCOMES = (
    "holding", "plan_b", "checkpoint", "accelerated_failed", "raise_frequency", "low_performance", "success", "fail",
    "excused",
)


@dataclass(frozen=True)
class PrevWeek:
    """Серии последней закрытой недели этого назначения (нули, если её нет)."""

    per_week: int | None = None
    plan_b: bool = False
    streak: int = 0
    low_streak: int = 0
    plan_b_streak: int = 0


@dataclass(frozen=True)
class WeekInput:
    per_week: int  # действующая цель недели (с учётом Плана Б)
    target: int  # цель уровня для чек-поинта
    plan_b: bool
    accelerated: bool
    already_checkpointed: bool  # чек-поинт уже взят, задание ждёт преемника
    done: int  # зачтённые отметки по условиям конкретной недели
    prev: PrevWeek = field(default_factory=PrevWeek)
    cadence: str = "daily"
    min_start: int | None = None
    target_choices: tuple[int, ...] = ()
    has_plan_b: bool = True
    days: int = 7  # учитываемых дней недели (без выпавших из-за сбоя)


def counted_days(data: dict[str, Any]) -> int:
    """Дни без выпавших из-за сбоя. В старых сохранённых итогах поля excused_days нет."""
    return data["days"] - data.get("excused_days", 0)


def week_goal(per_week: int, days: int) -> int:
    return min(per_week, days)


@dataclass(frozen=True)
class OfferSpec:
    kind: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class WeekResult:
    success: bool | None  # None — неделя не оценивается
    low: bool
    at_target: bool
    streak: int
    low_streak: int
    plan_b_streak: int
    outcome: str
    offer: OfferSpec | None = None
    drop_accelerated: bool = False

    @property
    def checkpoint(self) -> bool:
        return self.outcome == "checkpoint"


def lower_options(inp: WeekInput, below: int) -> list[int]:
    """Стартовые частоты ниже `below` для обоих ритмов; варианты целей выбираются при настройке."""
    if inp.min_start is None:
        return []
    return list(range(inp.min_start, below))


def inherited(inp: WeekInput) -> tuple[int, int, int]:
    """Серии из прошлой недели, если условия не менялись; иначе нули."""
    prev = inp.prev
    if prev.per_week != inp.per_week or prev.plan_b != inp.plan_b:
        return 0, 0, 0
    return prev.streak, prev.low_streak, prev.plan_b_streak


def evaluate_week(inp: WeekInput) -> WeekResult:
    """Итог недели по правилам brief («Уровни и чек-поинты», правила 1–3) и спецификации этапа 03."""
    goal = week_goal(inp.per_week, inp.days)
    at_target = inp.per_week >= inp.target and not inp.plan_b
    prev_streak, prev_low, prev_plan_b = inherited(inp)
    if inp.days == 0 and inp.done < inp.per_week:
        return WeekResult(None, False, at_target, prev_streak, prev_low, prev_plan_b, "excused")
    success = inp.done >= goal
    low = 2 * inp.done < goal

    if inp.already_checkpointed:
        # Только статистика: без предложений и нового чек-поинта.
        return WeekResult(success, low, at_target, prev_streak, prev_low, prev_plan_b, "holding")

    if inp.plan_b:
        # Успех на Плане Б учитывается отдельно; серия основного задания не растёт.
        plan_b_streak = prev_plan_b + 1 if success else 0
        offer = None
        if plan_b_streak > 0 and plan_b_streak % 2 == 0:
            offer = OfferSpec("plan_b_return", ("main", "stay"))
        return WeekResult(success, low, False, 0, 0, plan_b_streak, "plan_b", offer)

    streak = prev_streak + 1 if success else 0
    low_streak = prev_low + 1 if low else 0

    if inp.accelerated:
        if success and inp.per_week >= inp.target:
            return WeekResult(success, low, at_target, streak, low_streak, 0, "checkpoint")
        if not success:
            options = ["keep"] + [f"f:{n}" for n in lower_options(inp, inp.target)]
            return WeekResult(
                success, low, at_target, 0, low_streak if low else 0, 0, "accelerated_failed",
                OfferSpec("accelerated_failed", tuple(options)), drop_accelerated=True,
            )

    if success and inp.per_week >= inp.target and streak >= 2:
        return WeekResult(success, low, at_target, streak, low_streak, 0, "checkpoint")

    if success and inp.per_week < inp.target and streak >= 2 and streak % 2 == 0:
        raises = [n for n in (inp.per_week + 1, inp.per_week + 2) if inp.per_week < n <= inp.target]
        if raises:
            options = tuple(f"f:{n}" for n in raises) + ("stay",)
            return WeekResult(success, low, at_target, streak, low_streak, 0, "raise_frequency",
                              OfferSpec("raise_frequency", options))

    if low_streak >= 2:
        options = [f"f:{n}" for n in lower_options(inp, inp.per_week)]
        if inp.has_plan_b:
            options.append("plan_b")
        options.append("keep")
        return WeekResult(success, low, at_target, streak, 0, 0, "low_performance",
                          OfferSpec("low_performance", tuple(options)))

    return WeekResult(success, low, at_target, streak, low_streak, 0, "success" if success else "fail")


def stage_of(program_week: int) -> int:
    return min((program_week - 1) // 4 + 1, 5)


STAGE_TITLES = {1: "Фундамент", 2: "Баланс", 3: "Устойчивость", 4: "Свой режим", 5: "Продвинутый"}

STAGE_END_WEEKS = (4, 8, 12, 16, 18)
STAGE_NEXT = {
    1: "Дальше — «Баланс»: метод тарелки, режим сна и движение.",
    2: "Дальше — «Устойчивость»: вода, заготовки еды, утренний свет и тренировки.",
    3: "Дальше — «Свой режим»: пищевой дневник, продвинутые задания сна и активности.",
    4: "Дальше — «Продвинутый»: нормы питания за день, тренировки и поддержание сна.",
    5: "Дальше продолжай свой путь по уровням. После завершения направления — еженедельная проверка привычек.",
}
NUTRITION_80_20 = "Правило 80/20: 80% еды — по закреплённым привычкам, 20% — без чувства вины."


def stage_bounds(stage: int) -> tuple[int, int]:
    return (1 if stage == 1 else STAGE_END_WEEKS[stage - 2] + 1, STAGE_END_WEEKS[stage - 1])


def stage_title(stage: int) -> str:
    return STAGE_TITLES.get(stage, f"Этап {stage}")
