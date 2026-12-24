"""Схема альтернативы каталога и признаки неизменяемого снимка назначения."""

from typing import Any

from natrium.models import Level

ALTERNATIVE_RULE = "configured_alternative"
VARIANT_OPTIONS = "variant_options"
MAIN_VARIANT = "main"
ALTERNATIVE_VARIANT = "alternative"
COMPOSITION_LEVEL = "activity.three_activities"
ALTERNATIVE_TEXT_FIELDS = ("title", "task_text", "checklist_template", "plan_b_text", "why_text")
ALTERNATIVE_FIELDS = ALTERNATIVE_TEXT_FIELDS + (
    "cadence", "report_scope", "target_per_week", "min_start_per_week",
    "target_choices", "plan_b_target_per_week",
)


def supports_alternative(level: Level) -> bool:
    return level.tier == "advanced"


def configured_alternative(level: Level) -> dict[str, Any] | None:
    if supports_alternative(level):
        return (level.rules or {}).get(ALTERNATIVE_RULE)
    return None


def has_standard_composition(key: str, cadence: str, rules: dict | None) -> bool:
    composition = (rules or {}).get("composition")
    return (
        key in (COMPOSITION_LEVEL, "activity.combined_training") and cadence == "weekly"
        and isinstance(composition, list) and len(composition) == 2
        and all(isinstance(item, dict) and type(item.get("count")) is int for item in composition)
        and sum(item.get("kind") == "strength" and item["count"] == 2 for item in composition) == 1
        and sum(item.get("kind") == "other" and item["count"] in (1, 2, 3) for item in composition) == 1
    )
