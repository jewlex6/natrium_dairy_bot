"""Поля анкеты для расчёта нормы питания."""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    sex: Literal["male", "female"]
    age: int = Field(ge=19, le=78)
    height_cm: float = Field(ge=120, le=230, allow_inf_nan=False)
    weight_kg: float = Field(ge=30, le=300, allow_inf_nan=False)
    steps: Literal["low", "moderate", "high"]
    workouts_per_week: int = Field(ge=0, le=14)
    workout_minutes: int = Field(ge=0, le=300)
    goal: Literal["gain", "maintain", "cut"]

    @field_validator("weight_kg", mode="before")
    @classmethod
    def decimal_weight(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", value):
                return float(value.replace(",", "."))
        return value

    @model_validator(mode="after")
    def check_workout_minutes(self) -> Self:
        if bool(self.workouts_per_week) != bool(self.workout_minutes):
            raise ValueError("Проверьте количество и длительность тренировок")
        return self
