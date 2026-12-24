"""Демо-сервис Натриума (этап 06): сценарии, «Следующий день», сброс ученика, проигрыватель истории.

Всё «управление временем» доступно только здесь и только при DEMO_MODE для учеников с меткой «демо»
(`guard.ensure_demo`). Глобальные часы бота не меняются.
"""

from natrium.services.demo.food_diary import open_food_diary
from natrium.services.demo.guard import DemoDisabled, DemoError, DemoNotAllowed, ensure_demo
from natrium.services.demo.history import DEMO_LEVELS, HistoryPlayer
from natrium.services.demo.next_day import ALREADY_REQUESTED, process_demo_step, request_next_day
from natrium.services.demo.points import MAX_POINTS, parse_points, set_points
from natrium.services.demo.reset import reset_student
from natrium.services.demo.scenarios import SCENARIOS, Scenario, register
from natrium.services.demo import scenarios_b  # noqa: F401  (регистрирует сценарии задания B)

__all__ = [
    "ALREADY_REQUESTED", "DEMO_LEVELS", "DemoDisabled", "DemoError", "DemoNotAllowed", "HistoryPlayer", "MAX_POINTS",
    "SCENARIOS", "Scenario", "ensure_demo", "open_food_diary", "parse_points", "process_demo_step", "register",
    "request_next_day", "reset_student", "set_points",
]
