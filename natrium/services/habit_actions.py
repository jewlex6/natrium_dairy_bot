"""Контракт Mini App и одноразовые команды, привязанные к состоянию пользователя."""

import base64
import hmac
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import UserProfile
from natrium.services.app_texts import DEFAULT_LABELS, Labels

Page = Literal["home", "tasks", "settings", "stats", "path", "achievements", "library", "onboarding", "diary"]
FieldType = Literal["text", "time", "timezone", "number"]
Handler = Callable[[str | None], Awaitable[None]]
STALE = "Экран изменился. Откройте его заново"


class HabitError(ValueError):
    def __init__(self, detail: str, status: int = 422, *, explain: bool = False):
        super().__init__(detail)
        self.status = status
        # 409 с собственным текстом: клиент показывает его вместо общего «действие не выполнено».
        self.explain = explain


class HabitAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: str = Field(min_length=1, max_length=512)
    value: str | None = Field(default=None, max_length=500)


class Action(BaseModel):
    label: str
    action: str | None = None
    page: Page | None = None
    target: str | None = None
    url: str | None = None
    selected: bool | None = None
    primary: bool | None = None
    all_days: bool | None = None  # «Все дни»: фронтенд узнаёт кнопку по признаку, а не по подписи

    @model_validator(mode="after")
    def check_destination(self):
        if sum(item is not None for item in (self.action, self.page, self.url)) != 1:
            raise ValueError("У действия должна быть одна цель")
        if self.target is not None and self.page is None:
            raise ValueError("Подстраница требует страницу")
        return self


class InputField(BaseModel):
    action: str
    label: str
    type: FieldType
    value: str | None = None
    placeholder: str | None = None
    submit: str
    options: list[str] | None = None


class Metric(BaseModel):
    label: str
    value: str


class Progress(BaseModel):
    current: int
    total: int


class CalendarDay(BaseModel):
    day: int = Field(ge=1, le=31)
    symbol: str
    label: str


class Calendar(BaseModel):
    weeks: list[Annotated[list[CalendarDay | None], Field(min_length=7, max_length=7)]]


Difficulty = Literal[1, 2, 3, 4, 5]


class Strict(BaseModel):
    """Тип контракта Mini App: лишние поля запрещены, `from` доступен как `from_`."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# --- шапки экрана (Screen.hero), docs/design/miniapp-redesign.md ---------------------------------------------

class HeroTitle(Strict):
    type: Literal["title"] = "title"
    title: str
    text: str | None = None


class HeroDay(Strict):
    label: str
    state: Literal["done", "frozen", "today", "missed", "future", "off"]


class HeroStreak(Strict):
    type: Literal["streak"] = "streak"
    week: int
    stage: str
    streak: int
    points: int
    status: str
    days: list[HeroDay]


class HeroTask(Strict):
    type: Literal["task"] = "task"
    emoji: str
    title: str
    direction: str
    level: int
    difficulty: Difficulty
    week_done: int | None = None
    week_total: int | None = None


class HeroDirection(Strict):
    type: Literal["direction"] = "direction"
    emoji: str
    title: str
    text: str
    done: int
    total: int


class HeroShelf(Strict):
    type: Literal["shelf"] = "shelf"
    emoji: str
    title: str
    text: str
    studied: int
    total: int
    hint: str | None = None


class HeroOnboarding(Strict):
    type: Literal["onboarding"] = "onboarding"
    step: int
    steps: int
    label: str | None = None
    title: str
    text: str | None = None
    back: Action | None = None


Hero = Annotated[
    Union[HeroTitle, HeroStreak, HeroTask, HeroDirection, HeroShelf, HeroOnboarding], Field(discriminator="type"),
]


# --- карточки (Card.view) ---------------------------------------------------------------------------------------

class ChecklistRow(Strict):
    emoji: str
    text: str
    hint: str | None = None
    state: Literal["done", "wait", "not_today", "postponed", "failed", "missed"]


class ChecklistView(Strict):
    type: Literal["checklist"] = "checklist"
    date: str
    rows: list[ChecklistRow]
    open: Action | None = None


class NextChecklistView(Strict):
    type: Literal["next_checklist"] = "next_checklist"
    when: str
    time: str | None = None
    relative: str | None = None
    send: Action | None = None
    note: str | None = None


class FreezePurchaseView(Strict):
    type: Literal["freeze_purchase"] = "freeze_purchase"
    freezes: int = Field(ge=0, le=2)
    capacity: Literal[2] = 2
    price: int = Field(gt=0)
    available_points: int = Field(ge=0)
    missing_points: int = Field(ge=0)
    buy: Action | None = None

    @model_validator(mode="after")
    def check_purchase(self):
        if self.missing_points != max(self.price - self.available_points, 0):
            raise ValueError("Неверная сумма недостающих очков")
        if self.buy is not None and (
            self.buy.action is None or self.freezes == self.capacity or self.missing_points
        ):
            raise ValueError("Покупка недоступна")
        return self


class SectionsView(Strict):
    type: Literal["sections"] = "sections"
    links: list[Action]


class ChallengeRow(Strict):
    code: str
    emoji: str
    title: str
    text: str | None = None  # нет текста — на этой неделе челленджа нет
    points: int | None = None
    completed: bool
    expanded: bool | None = None  # раскрыть сразу: только в предпросмотре админки
    mark: Action | None = None


class ChallengesView(Strict):
    type: Literal["challenges"] = "challenges"
    week: int
    rows: list[ChallengeRow]


class TaskView(Strict):
    type: Literal["task"] = "task"
    emoji: str
    direction: str
    title: str
    level: int
    difficulty: Difficulty
    text: str | None = None
    is_new: bool | None = None
    week_done: int | None = None
    week_total: int | None = None
    goal: str | None = None
    checkpoint_weeks: int | None = None
    primary: Action | None = None
    about: Action | None = None
    scheduled: str | None = None


class TimeWindow(Strict):
    from_: str = Field(alias="from")
    to: str


class TaskWhatView(Strict):
    type: Literal["task_what"] = "task_what"
    text: str
    chips: list[str]
    window: TimeWindow | None = None


class WhyView(Strict):
    type: Literal["why"] = "why"
    text: str
    detail: str | None = None


class PrepView(Strict):
    type: Literal["prep"] = "prep"
    points: int
    title: str
    text: str
    done: bool
    action: Action | None = None


class MaterialView(Strict):
    type: Literal["material"] = "material"
    kind: Literal["post", "video", "podcast", "card", "template"]
    title: str
    text: str | None = None
    meta: str | None = None
    source: str | None = None
    url: str | None = None
    study: Action | None = None
    ready: bool
    studied: bool
    is_new: bool | None = None


class HeadingView(Strict):
    type: Literal["heading"] = "heading"
    text: str


class RopeView(Strict):
    type: Literal["rope"] = "rope"
    emoji: str
    title: str
    done: int
    total: int
    current: str | None = None
    maintenance: bool
    open: Action


class LadderLevel(Strict):
    level: int
    title: str
    difficulty: Difficulty
    state: Literal["done", "current", "pending", "scheduled", "locked"]
    note: str | None = None
    action: Action | None = None


class LadderView(Strict):
    type: Literal["ladder"] = "ladder"
    levels: list[LadderLevel]


class TransitionView(Strict):
    type: Literal["transition"] = "transition"
    steps: list[str]
    text: str


class PointsStep(Strict):
    title: str
    from_: int = Field(alias="from")


class PointsView(Strict):
    type: Literal["points"] = "points"
    points: int
    status: str
    ladder: list[PointsStep]
    next_hint: str | None = None
    streak: int
    best: int
    freezes: int
    freeze: FreezePurchaseView
    calendar: Action


class PlatesRow(Strict):
    emoji: str
    title: str
    done: int
    total: int


class PlatesView(Strict):
    type: Literal["plates"] = "plates"
    title: str
    text: str
    rows: list[PlatesRow]


class DonutItem(Strict):
    label: str
    percent: int


class DonutsView(Strict):
    type: Literal["donuts"] = "donuts"
    title: str
    text: str
    items: list[DonutItem]


class ExplainView(Strict):
    type: Literal["explain"] = "explain"
    title: str
    text: str


class MedalView(Strict):
    type: Literal["medal"] = "medal"
    icon: str
    title: str
    condition: str
    unlocked: str | None = None


class TopicView(Strict):
    type: Literal["topic"] = "topic"
    emoji: str
    title: str
    studied: int
    total: int
    new_count: int
    separate: bool
    open: Action


class LevelsRowItem(Strict):
    level: int
    title: str
    difficulty: Difficulty
    state: Literal["done", "current", "locked"]
    open: Action | None = None
    selected: bool = False


class LevelsRowGeneral(Strict):
    """Первая строка списка уровней: общие материалы темы."""

    open: Action
    selected: bool


class LevelsRowView(Strict):
    type: Literal["levels_row"] = "levels_row"
    general: LevelsRowGeneral
    items: list[LevelsRowItem]


class FilterItem(Strict):
    label: str
    count: int
    selected: bool
    open: Action


class FilterView(Strict):
    type: Literal["filter"] = "filter"
    items: list[FilterItem]


class PagerView(Strict):
    type: Literal["pager"] = "pager"
    shown: int
    total: int
    prev: Action | None = None
    next: Action | None = None


class ModeView(Strict):
    type: Literal["mode"] = "mode"
    value: Literal["morning", "evening"]
    morning: Action
    evening: Action
    hint_morning: str
    hint_evening: str


class TimeView(Strict):
    type: Literal["time"] = "time"
    value: str
    from_: str = Field(alias="from")
    to: str
    field: InputField


class TimezoneView(Strict):
    type: Literal["timezone"] = "timezone"
    value: str | None = None
    label: str | None = None
    now: str | None = None
    field: InputField
    detect: Action | None = None
    aliases: dict[str, str] | None = None  # старое имя пояса → действующее: им клиент приводит пояс телефона


class RemindersView(Strict):
    type: Literal["reminders"] = "reminders"
    enabled: bool
    text: str
    toggle: Action


class GoalView(Strict):
    type: Literal["goal"] = "goal"
    style: Literal["bib", "note"]
    label: str
    value: str | None = None
    field: InputField
    skip: Action | None = None


SetupStep = Literal["variant", "frequency", "days", "params", "prep", "done"]


class SetupView(Strict):
    type: Literal["setup"] = "setup"
    emoji: str
    direction: str
    title: str
    level: int
    difficulty: Difficulty
    state: Literal["open", "done", "closed"]
    summary: str | None = None
    open: Action | None = None
    step: SetupStep | None = None
    text: str | None = None
    note: str | None = None
    hint: str | None = None  # короткая пометка у выбора дней: «ровно 3»
    target: int | None = None


class CouponItem(Strict):
    emoji: str
    task: str
    title: str
    text: str
    points: int
    done: bool
    action: Action | None = None


class CouponsView(Strict):
    type: Literal["coupons"] = "coupons"
    items: list[CouponItem]


class PlanItem(Strict):
    emoji: str
    text: str


class FinishView(Strict):
    type: Literal["finish"] = "finish"
    plan: list[PlanItem]
    start: Action


class DiaryDayView(Strict):
    type: Literal["diary_day"] = "diary_day"
    label: str
    date: str
    prev: Action | None = None
    next: Action | None = None


class DiaryEntryView(Strict):
    type: Literal["diary_entry"] = "diary_entry"
    emoji: str
    meal: str
    time: str
    text: str | None = None
    photos: list[str]
    unset: Literal[True] | None = None


class DiaryEmptyView(Strict):
    type: Literal["diary_empty"] = "diary_empty"
    title: str
    text: str


class DiaryLockedView(Strict):
    type: Literal["diary_locked"] = "diary_locked"
    level: int | None = None  # нет номера, если уровень отключён в каталоге
    current: int
    total: int
    title: str
    text: str
    open: Action


class SurveyView(Strict):
    type: Literal["survey"] = "survey"
    title: str
    step: str | None = None  # «Вопрос 2 из 4»; нет в итоге опроса
    text: str
    options: list[Action]


View = Annotated[
    Union[
        ChecklistView, NextChecklistView, SectionsView, ChallengesView, TaskView, TaskWhatView, WhyView, PrepView,
        MaterialView, HeadingView, RopeView, LadderView, TransitionView, PointsView, PlatesView, DonutsView,
        ExplainView, MedalView, TopicView, LevelsRowView, FilterView, PagerView, ModeView, TimeView, TimezoneView,
        RemindersView, GoalView, SetupView, CouponsView, FinishView, DiaryDayView, DiaryEntryView, DiaryEmptyView,
        DiaryLockedView, SurveyView,
    ],
    Field(discriminator="type"),
]


class Card(BaseModel):
    title: str | None = None
    text: str | None = None
    metrics: list[Metric] | None = None
    actions: list[Action] | None = None
    field: InputField | None = None
    calendar: Calendar | None = None
    view: View | None = None


class Screen(BaseModel):
    page: Page
    title: str
    subtitle: str | None = None
    progress: Progress | None = None
    hero: Hero | None = None
    cards: list[Card]
    notice: str | None = None
    texts: dict[str, str] | None = None  # клиентские подписи, отличающиеся от заводских


@dataclass(frozen=True)
class Command:
    handler: Handler
    takes_value: bool


@dataclass
class HabitContext:
    session: AsyncSession
    profile: UserProfile
    now: datetime
    secret: str
    session_key: str
    page: str
    target: str | None
    commands: dict[str, Command] = field(default_factory=dict, init=False)
    redraw_ids: list[int] = field(default_factory=list, init=False)
    redraw_surveys: list[int] = field(default_factory=list, init=False)
    # (id опроса, итог) — только в ответе на последний ответ опроса
    survey_done: tuple[int, str] | None = field(default=None, init=False)
    settings: Settings | None = None
    t: Labels = DEFAULT_LABELS
    notice: str | None = field(default=None, init=False)

    @property
    def user_id(self) -> int:
        return self.profile.user_id

    def _sign(self, payload: str) -> str:
        message = f"natrium-habits-v1:{self.user_id}:{self.session_key}:{payload}"
        return hmac.digest(self.secret.encode(), message.encode(), "sha256").hex()

    def _register(self, key: str, handler: Handler, *, takes_value: bool) -> str:
        data = [self.page, self.target, key, self.profile.updated_at.isoformat()]
        payload = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode("ascii")
        token = f"{payload}.{self._sign(payload)}"
        self.commands[token] = Command(handler, takes_value)
        return token

    def button(
        self, label: str, key: str, handler: Handler, *, selected: bool | None = None, primary: bool | None = None,
        all_days: bool | None = None,
    ) -> Action:
        return Action(
            label=label, action=self._register(key, handler, takes_value=False), selected=selected, primary=primary,
            all_days=all_days,
        )

    def input(
        self, label: str, type: FieldType, key: str, handler: Handler, *, value: str | None = None,
        placeholder: str | None = None, options: list[str] | None = None, submit: str | None = None,
    ) -> InputField:
        return InputField(
            action=self._register(key, handler, takes_value=True), label=label, type=type, value=value,
            placeholder=placeholder, options=options, submit=submit or self.t("app.common.save"),
        )

    def locate(self, token: str) -> None:
        payload, separator, signature = token.partition(".")
        if not separator or not signature.isascii() or not hmac.compare_digest(signature, self._sign(payload)):
            raise HabitError(STALE, 409)
        # Подпись проверена, поэтому здесь разбирается только выпущенный сервером адрес.
        self.page, self.target, _, _ = json.loads(base64.urlsafe_b64decode(payload))

    async def apply(self, data: HabitAction) -> None:
        command = self.commands.get(data.action)
        if command is None:
            raise HabitError(STALE, 409)
        if command.takes_value != (data.value is not None):
            raise HabitError(self.t("app.error.value"))
        before = self.profile.updated_at
        await command.handler(data.value)
        await self.session.flush()
        await self.session.refresh(self.profile, ["updated_at"])
        # Даже успешная операция без изменения полей погашает все команды этого экрана.
        self.profile.updated_at = max(before, self.profile.updated_at) + timedelta(microseconds=1)
        await self.session.flush()
        self.commands.clear()
