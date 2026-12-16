"""Правила личной недели (этап 03): чистые функции без БД и без Telegram.

Вход — условия направления на неделе и число выполнений, выход — итог недели: успех, счётчики подряд,
исход (`outcome`) и предложение пользователю. Серии берутся из ПОСЛЕДНЕЙ закрытой недели того же назначения
(не обязательно предыдущей: так восстанавливается прогресс отложенного задания), но обнуляются, если у той
недели другая частота или другой режим (основное / План Б).

Исходы: holding · plan_b · checkpoint · accelerated_failed · raise_frequency · low_performance · success · fail.
"""

from dataclasses import dataclass, field

OUTCOMES = (
    "holding", "plan_b", "checkpoint", "accelerated_failed", "raise_frequency", "low_performance", "success", "fail",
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


@dataclass(frozen=True)
class OfferSpec:
    kind: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class WeekResult:
    success: bool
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
    """Частоты ниже `below`, которые можно предложить: от min_start (ежедневные) или меньшие варианты цели."""
    if inp.cadence == "weekly":
        return sorted(c for c in inp.target_choices if c < below)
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
    success = inp.done >= inp.per_week
    low = 2 * inp.done < inp.per_week
    at_target = inp.per_week >= inp.target and not inp.plan_b
    prev_streak, prev_low, prev_plan_b = inherited(inp)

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


def challenge_position(program_week: int, total: int = 16) -> int:
    """Мини-челлендж привязан к номеру программной недели; после последнего список повторяется."""
    return (program_week - 1) % total + 1


def stage_of(program_week: int) -> int:
    return (program_week - 1) // 4 + 1


STAGE_TITLES = {1: "Фундамент", 2: "Баланс", 3: "Устойчивость", 4: "Свой режим"}


def stage_title(stage: int) -> str:
    return STAGE_TITLES.get(stage, f"Этап {stage}")
