"""Настройки профиля и карточек программы для Mini App."""

from datetime import time
from functools import cache, partial
from zoneinfo import ZoneInfo

from sqlalchemy import select

from natrium.bot.keyboards import habit_menu
from natrium.models import Assignment, Direction, Level
from natrium.services import assignments as asg, schedule
from natrium.services.events import record_event
from natrium.services.habit_actions import (
    Action, Card, CouponItem, CouponsView, FinishView, GoalView, HabitContext, HabitError, HeroOnboarding, HeroTitle,
    Metric, ModeView, PlanItem, Progress, RemindersView, STALE, Screen, SetupView, TimeView, TimezoneView,
)
from natrium.services.level_variants import MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.path import level_infos, snapshot_difficulty
from natrium.services.progression_outbox import enqueue_message
from natrium.services.rewards import get_rewards
from natrium.services.rewards_rules import POINTS
from natrium.services.timezone_detect import iana_zones
from natrium.services.timezones import TIMEZONES, tz_label

PROFILE_STEPS = ("timezone", "mode", "time", "goal_long", "goal_short")
SETUP_STEPS = ("variant", "frequency", "days", "params", "prep", "done")
STEP_LABELS = {
    "timezone": "Часовой пояс", "mode": "Утро или вечер", "time": "Время чек-листа", "goal_long": "Цель на год",
    "goal_short": "Цель на недели", "tasks": "Задания", "prep": "Первые шаги", "done": "Готово",
}
MODE_LABELS = {schedule.MORNING: "Утром за вчера", schedule.EVENING: "Вечером за сегодня"}
GOALS = {"goal_long": "Долгосрочная цель", "goal_short": "Цель на ближайшие недели"}
GOAL_LABELS = {"goal_long": "Моя цель на год", "goal_short": "На ближайшие недели"}
DEFAULT_TIMES = {schedule.MORNING: time(8, 30), schedule.EVENING: time(20, 0)}
DAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


@cache
def timezone_options() -> list[str]:
    zones = iana_zones()
    preferred = [zone for zone in ("UTC", *(zone for _, zone in TIMEZONES)) if zone in zones]
    return [*preferred, *sorted(zones.difference(preferred))]


def clear_prompt(ctx: HabitContext) -> None:
    ctx.profile.awaiting_input = None
    ctx.profile.timezone_request = None
    ctx.profile.prompt_message_id = None


def advance(ctx: HabitContext, step: str) -> None:
    clear_prompt(ctx)
    ctx.profile.onboarding_step = step
    ctx.target = None


async def onboarding_back(ctx: HabitContext, previous: str, _value: str | None) -> None:
    if ctx.profile.onboarding_completed_at is not None:
        raise HabitError(STALE, 409)
    advance(ctx, previous)


async def save_timezone(ctx: HabitContext, value: str | None) -> None:
    zone = value.strip() if value is not None else ctx.profile.timezone
    if len(zone) > 64 or zone not in iana_zones():
        raise HabitError("Выберите часовой пояс из списка")
    ctx.profile.timezone = zone
    if ctx.page == "onboarding":
        advance(ctx, "mode")
    else:
        clear_prompt(ctx)
        ctx.notice = "Часовой пояс сохранён"


async def save_mode(ctx: HabitContext, mode: str, _value: str | None) -> None:
    if ctx.page == "onboarding":
        ctx.profile.checklist_mode = mode
        advance(ctx, "time")
    else:
        ctx.profile.checklist_mode = mode
        clear_prompt(ctx)
        ctx.target = None
        ctx.notice = "Режим сохранён"


async def save_time(ctx: HabitContext, mode: str, value: str | None) -> None:
    at = schedule.parse_time(value or "")
    if at is None or not schedule.time_allowed(mode, at):
        raise HabitError(f"Укажите время от {schedule.time_range_text(mode)}")
    ctx.profile.checklist_mode = mode
    ctx.profile.checklist_time = at
    if ctx.page == "onboarding":
        advance(ctx, "goal_long")
    else:
        clear_prompt(ctx)
        ctx.notice = "Расписание сохранено"


async def save_goal(ctx: HabitContext, key: str, value: str | None) -> None:
    if value is not None:
        goal = value.strip()
        if "\x00" in goal:
            raise HabitError("Проверьте текст цели")
        if not goal and ctx.page == "onboarding":
            raise HabitError("Введите цель или пропустите шаг")
        setattr(ctx.profile, key, goal or None)
    if ctx.page == "onboarding":
        advance(ctx, "goal_short" if key == "goal_long" else "tasks")
    else:
        clear_prompt(ctx)
        ctx.notice = "Цель сохранена"


async def save_reminder(ctx: HabitContext, _value: str | None) -> None:
    ctx.profile.reminders_enabled = not ctx.profile.reminders_enabled
    ctx.notice = "Настройки напоминаний сохранены"


async def reject_detect(_value: str | None) -> None:
    # Действие `detect` только помечает, что фронтенд определяет зону сам и отправляет её через `field`.
    raise HabitError("Выберите часовой пояс из списка")


def local_clock(ctx: HabitContext, zone: str) -> str:
    return ctx.now.astimezone(ZoneInfo(zone)).strftime("%H:%M")


def timezone_card(ctx: HabitContext, *, first_step: bool = False) -> Card:
    current_zone = ctx.profile.timezone if ctx.profile.timezone in iana_zones() else None
    field = ctx.input(
        "Часовой пояс", "timezone", "timezone", partial(save_timezone, ctx),
        value=None if first_step else current_zone,
        placeholder="Выберите часовой пояс",
        options=timezone_options(),
    )
    keep = [
        ctx.button(f"Оставить {tz_label(current_zone, ctx.now)}", "keep-zone", partial(save_timezone, ctx))
    ] if first_step and current_zone is not None else None
    return Card(
        title="Часовой пояс", field=field, actions=keep,
        view=TimezoneView(
            value=current_zone, label=tz_label(current_zone, ctx.now) if current_zone else None,
            now=local_clock(ctx, current_zone) if current_zone else None, field=field,
            detect=ctx.button("Определить по телефону", "detect-zone", reject_detect),
        ),
    )


def time_card(ctx: HabitContext, mode: str) -> Card:
    current = ctx.profile.checklist_time
    allowed = current if current and schedule.time_allowed(mode, current) else None
    field = ctx.input(
        "Местное время", "time", f"time:{mode}", partial(save_time, ctx, mode),
        value=allowed.strftime("%H:%M") if allowed else None,
        placeholder="08:30" if mode == schedule.MORNING else "20:00",
    )
    low, high = schedule.TIME_RANGES[mode]
    return Card(
        title="Время чек-листа",
        text=f"{MODE_LABELS[mode]}\nДопустимое время: {schedule.time_range_text(mode)}",
        field=field,
        view=TimeView(
            value=(allowed or DEFAULT_TIMES[mode]).strftime("%H:%M"), from_=low.strftime("%H:%M"),
            to=high.strftime("%H:%M"), field=field,
        ),
    )


def goal_card(ctx: HabitContext, key: str, *, skip: bool = False) -> Card:
    field = ctx.input(GOALS[key], "text", key, partial(save_goal, ctx, key), value=getattr(ctx.profile, key))
    skip_action = ctx.button("Пропустить", f"skip:{key}", partial(save_goal, ctx, key)) if skip else None
    return Card(
        title=GOALS[key],
        text="Что вы хотите изменить за год?" if skip and key == "goal_long" else None,
        field=field, actions=[skip_action] if skip_action else None,
        view=GoalView(
            style="bib" if key == "goal_long" else "note", label=GOAL_LABELS[key], value=getattr(ctx.profile, key),
            field=field, skip=skip_action,
        ),
    )


def settings_screen(ctx: HabitContext) -> Screen:
    profile = ctx.profile
    mode = profile.checklist_mode or schedule.MORNING
    hero = HeroTitle(
        title="Настройки",
        text="Подстрой программу под свой ритм. Изменения начнут действовать со следующего чек-листа.",
    )
    if ctx.target is not None:
        if ctx.target not in MODE_LABELS:
            raise HabitError("Раздел настроек не найден", 404)
        return Screen(
            page="settings", title="Настройки", hero=hero,
            cards=[time_card(ctx, ctx.target)],
        )
    modes = [
        ctx.button(label, f"mode:{code}", partial(save_mode, ctx, code), selected=code == mode)
        if profile.checklist_time and schedule.time_allowed(code, profile.checklist_time)
        else Action(label=label, page="settings", target=code, selected=code == mode)
        for code, label in MODE_LABELS.items()
    ]
    reminders = ctx.button(
        "Отключить" if profile.reminders_enabled else "Включить", "reminders", partial(save_reminder, ctx),
    )
    return Screen(page="settings", title="Настройки", hero=hero, cards=[
        Card(title="Когда отмечать день", actions=modes, view=ModeView(
            value="morning" if mode == schedule.MORNING else "evening", morning=modes[0], evening=modes[1],
            hint_morning="за вчерашний день", hint_evening="за сегодняшний день",
        )),
        time_card(ctx, mode),
        timezone_card(ctx),
        Card(
            title="Напоминания", actions=[reminders],
            metrics=[Metric(label="Статус", value="Включены" if profile.reminders_enabled else "Отключены")],
            view=RemindersView(
                enabled=profile.reminders_enabled,
                text=(
                    "Напомним, если чек-лист ещё не отмечен" if profile.reminders_enabled
                    else "Напоминания отключены"
                ),
                toggle=reminders,
            ),
        ),
        *(goal_card(ctx, key) for key in GOALS),
    ])


def setup_target(assignment_id: int) -> str:
    return f"setup:{assignment_id}"


def assignment_version(a: Assignment) -> str:
    return f"{a.id}:{a.updated_at.isoformat()}"


async def finish_onboarding(ctx: HabitContext, _value: str | None = None) -> None:
    p = ctx.profile
    if not p.checklist_mode or not p.checklist_time:
        advance(ctx, "mode" if not p.checklist_mode else "time")
        return
    if p.program_start_date is None:
        p.program_start_date = schedule.first_report_date(ctx.now, p.checklist_mode, p.checklist_time, p.timezone)
    p.onboarding_completed_at = ctx.now
    advance(ctx, "done")
    await record_event(
        ctx.session, user_id=p.user_id, kind="onboarding_completed", event_key=f"onboarding_completed:{p.user_id}",
        occurred_at=ctx.now, payload={"program_start_date": p.program_start_date.isoformat()},
    )
    # Настройка прошла в Mini App: постоянное меню в чате появляется вместе с этим сообщением.
    await enqueue_message(
        ctx.session, user_id=p.user_id, kind="menu", ref_key=f"menu:{p.user_id}", not_before=ctx.now,
        body="Настройка завершена. Кнопки чек-листа, дневника питания и приложения теперь внизу чата.",
        reply_markup=habit_menu(),
    )
    ctx.page = "home"
    ctx.notice = "Настройка программы завершена"


async def initial_assignments(ctx: HabitContext) -> tuple[list[Level], set[str]]:
    levels = await asg.first_levels(ctx.session)
    if len(levels) != 3:
        raise HabitError("Стартовые задания временно недоступны", 503)
    active = {a.direction_code for a in await asg.active_assignments(ctx.session, ctx.user_id)}
    return levels, active


async def settle_setup(ctx: HabitContext, a: Assignment) -> None:
    result = await asg.finish_card(ctx.session, a, now=ctx.now)
    if result is None:
        return
    if ctx.profile.onboarding_completed_at is None:
        levels, active = await initial_assignments(ctx)
        if all(level.direction_code in active for level in levels):
            await finish_onboarding(ctx)
        return
    ctx.redraw_ids.extend(result.redraw_checklist_ids)
    ctx.notice = (
        "Новое задание уже действует"
        if result.applied_now else f"Новое задание начнётся с недели {result.starts_program_week}"
    )


async def start_setup(ctx: HabitContext, level: Level, _value: str | None) -> None:
    # После взятия блокировки профиля перечитываем ожидающее назначение в доменном сервисе.
    a = await asg.create_setup_assignment(ctx.session, ctx.user_id, level)
    clear_prompt(ctx)
    await settle_setup(ctx, a)


async def change_setup(
    ctx: HabitContext, assignment_id: int, version: str, operation: str, argument: str | int | bool | None,
    value: str | None,
) -> None:
    if operation == "prep" and argument is True:
        await get_rewards(ctx.session, ctx.user_id)
    a = await asg.get_owned_setup(ctx.session, ctx.user_id, assignment_id)
    if assignment_version(a) != version:
        raise HabitError(STALE, 409)
    if operation == "variant":
        await asg.choose_variant(ctx.session, a, str(argument))
    elif operation == "frequency":
        await asg.choose_frequency(ctx.session, a, int(argument))
    elif operation == "already":
        await asg.mark_already_doing(ctx.session, a)
    elif operation == "day":
        await asg.toggle_day(ctx.session, a, int(argument))
    elif operation == "all_days":
        await asg.toggle_all_days(ctx.session, a)
    elif operation == "confirm":
        await asg.confirm_days(ctx.session, a)
    elif operation == "param":
        at = schedule.parse_time(value or "")
        if at is None:
            raise HabitError("Укажите время в формате ЧЧ:ММ")
        await asg.set_param(ctx.session, a, str(argument), at)
    elif operation == "prep":
        await asg.answer_prep_step(ctx.session, a, done=bool(argument), now=ctx.now)
    elif operation != "finish":
        raise HabitError(STALE, 409)
    clear_prompt(ctx)
    await settle_setup(ctx, a)


def setup_summary(a: Assignment) -> str:
    """Что настроено в задании: частота и дни."""
    count = asg.week_target(a)
    days = " ".join(DAYS[i] for i in sorted(a.planned_weekdays or []))
    return " · ".join(filter(None, (f"{count} {plural_times(count)} в неделю", days)))


def plural_times(count: int) -> str:
    return "раз" if count % 10 not in (2, 3, 4) or 12 <= count % 100 <= 14 else "раза"


async def setup_view(
    ctx: HabitContext, a: Assignment, direction: Direction, state: str, *, summary: str | None = None,
    open_action: Action | None = None, **extra,
) -> SetupView:
    infos = await level_infos(ctx.session)
    info = infos.get(a.level_id)
    return SetupView(
        emoji=direction.emoji, direction=direction.title, title=a.level_snapshot["title"],
        level=info.position if info else 1, difficulty=snapshot_difficulty(a, infos), state=state,
        summary=summary, open=open_action, **extra,
    )


async def setup_cards(ctx: HabitContext, a: Assignment, direction: Direction) -> list[Card]:
    snap = a.level_snapshot
    version = assignment_version(a)

    def command(operation: str, argument: str | int | bool | None):
        key = f"{version}:{operation}:{argument}"
        return key, partial(change_setup, ctx, a.id, version, operation, argument)

    def button(label: str, operation: str, argument=None, **flags) -> Action:
        return ctx.button(label, *command(operation, argument), **flags)

    step = a.setup_step
    target_per_week = a.target_per_week
    details_text = "\n\n".join(filter(None, (
        snap.get("task_text"), snap.get("why_text"), *asg.setup_hints(snap),
        "«Уже делаю это» — если это у тебя уже получается, проверим за неделю и пойдём дальше."
        if step in ("frequency", "days") and not a.already_doing else None,
    )))
    view = await setup_view(
        ctx, a, direction, "open", step=step if step in SETUP_STEPS else None,
        text=details_text,
        target=int(target_per_week) if step == "frequency" and target_per_week else None,
    )
    details_title = f"{direction.emoji} {snap['title']}"
    goal = Metric(label="Цель в неделю", value=str(a.target_per_week or snap["target_per_week"]))
    if a.setup_step == "variant":
        cards = [Card(title=details_title, view=view)]
        for key, option in snap[VARIANT_OPTIONS].items():
            label = "Основное задание" if key == MAIN_VARIANT else "Альтернативное задание"
            cards.append(Card(
                title=f"{direction.emoji} {label} · {option['title']}",
                text=option["task_text"],
                metrics=[Metric(label="Цель в неделю", value=str(option["target_per_week"]))],
                actions=[button("Выбрать", "variant", key, primary=True)],
            ))
        return cards
    if step == "frequency":
        heading_text = "Выберите цель уровня" if a.target_per_week is None else "Выберите стартовую частоту в неделю"
        view.note = heading_text
        controls: dict = {"actions": [
            *(button(str(n), "frequency", n) for n in asg.frequency_options(a)),
            button("Уже делаю это", "already", selected=a.already_doing),
        ]}
    elif step == "days":
        count = asg.week_target(a)
        heading_text = "Дни задания"
        description = f"Выберите ровно {count} дн." if snap["cadence"] == "weekly" else f"Выберите не менее {count} дн."
        actions = [button(day, "day", i, selected=i in (a.planned_weekdays or [])) for i, day in enumerate(DAYS)]
        if asg.can_select_all_days(a):
            actions.append(button("Все дни", "all_days", selected=len(a.planned_weekdays or []) == 7))
        if not a.already_doing:
            actions.append(button("Уже делаю это", "already"))
        if asg.days_error(a) is None:
            actions.append(button("Подтвердить дни", "confirm", primary=True))
        controls = {"actions": actions, "note": description}
        view.note = description
    elif step == "params":
        param = asg.missing_required_params(a)[0]
        heading_text = "Параметры задания"
        controls = {"field": ctx.input(
            param["label"], "time", *command("param", param["key"]), placeholder="07:00", submit="Продолжить",
        )}
    elif step == "prep":
        done = button("Сделано", "prep", True, primary=True)
        skip = button("Пропустить", "prep", False)
        return [
            Card(title=details_title, text=details_text, metrics=[goal], view=view),
            Card(
                title="Подготовительный шаг", text=snap["prep_step_text"], actions=[done, skip],
                metrics=[Metric(label="За выполнение", value=f"+{POINTS['prep_step']} очков")],
                view=CouponsView(items=[CouponItem(
                    emoji=direction.emoji, task=snap["title"], title="Подготовительный шаг",
                    text=snap["prep_step_text"], points=POINTS["prep_step"], done=False, action=done,
                )]),
            ),
        ]
    elif step == "done":
        heading_text = "Завершить настройку"
        controls = {"actions": [button("Завершить настройку", "finish", primary=True)]}
    else:
        raise HabitError("Карточка временно недоступна", 409)
    note = controls.pop("note", None)
    return [Card(
        title=details_title, text="\n\n".join(filter(None, (details_text, heading_text, note))), metrics=[goal],
        view=view, **controls,
    )]


MODE_HINTS = {
    schedule.MORNING: "Отмечаю вчерашний день, пока он свеж в памяти",
    schedule.EVENING: "Подвожу итог сегодняшнего дня перед сном",
}


async def onboarding_plan(ctx: HabitContext) -> list[PlanItem]:
    rows = []
    directions = {d.code: d for d in await ctx.session.scalars(select(Direction))}
    for a in await asg.active_assignments(ctx.session, ctx.user_id):
        direction = directions[a.direction_code]
        rows.append(PlanItem(emoji=direction.emoji, text=f"{a.level_snapshot['title']} · {setup_summary(a)}"))
    p = ctx.profile
    if p.checklist_mode and p.checklist_time:
        when = "утром" if p.checklist_mode == schedule.MORNING else "вечером"
        rows.append(PlanItem(
            emoji="⏰", text=f"Чек-лист в Telegram · {when} в {schedule.format_time(p.checklist_time)}",
        ))
    return rows


async def onboarding_screen(ctx: HabitContext) -> Screen:
    p = ctx.profile
    step = p.onboarding_step or "timezone"
    current = PROFILE_STEPS.index(step) if step in PROFILE_STEPS else len(PROFILE_STEPS)
    total = len(PROFILE_STEPS) + 3
    hero = None
    label = STEP_LABELS.get(step, STEP_LABELS["tasks"])
    if step == "timezone":
        cards = [timezone_card(ctx, first_step=True)]
        hero = ("Где вы сейчас?", "Чтобы чек-лист приходил в ваше утро, а не в чужое.")
    elif step == "mode":
        actions = [
            ctx.button(label, f"mode:{code}", partial(save_mode, ctx, code)) for code, label in MODE_LABELS.items()
        ]
        cards = [Card(title="Когда получать чек-лист", actions=actions, view=ModeView(
            value="evening" if p.checklist_mode == schedule.EVENING else "morning",
            morning=actions[0], evening=actions[1],
            hint_morning=MODE_HINTS[schedule.MORNING], hint_evening=MODE_HINTS[schedule.EVENING],
        ))]
        hero = ("Когда удобнее отмечать день?", "Чек-лист придёт в выбранное время, отметки займут минуту.")
    elif step == "time":
        mode = p.checklist_mode or schedule.MORNING
        cards = [time_card(ctx, mode)]
        hero = ("Во сколько присылать чек-лист?", f"{MODE_LABELS[mode]}: выберите время между "
                f"{schedule.time_range_text(mode).replace('–', ' и ')}.")
    elif step in GOALS:
        cards = [goal_card(ctx, step, skip=True)]
        hero = (
            ("Ради чего всё это?", "Цель на год будет на виду, когда захочется всё бросить.") if step == "goal_long"
            else ("Что ближе всего?", "Цель на ближайшие недели: маленький шаг, который можно удержать.")
        )
    elif step in ("tasks", "done"):
        levels, active = await initial_assignments(ctx)
        missing = [level for level in levels if level.direction_code not in active]
        current += len(levels) - len(missing)
        if not missing:
            start = ctx.button("Начать программу", "complete-onboarding", partial(finish_onboarding, ctx), primary=True)
            plan = await onboarding_plan(ctx)
            cards = [Card(
                title="Твой план", text="\n".join(f"{row.emoji} {row.text}" for row in plan), actions=[start],
                view=FinishView(plan=plan, start=start),
            )]
            when = (
                f" Чек-лист придёт в Telegram в {schedule.format_time(p.checklist_time)}."
                if p.checklist_time else ""
            )
            label = STEP_LABELS["done"]
            hero = ("Регистрация окончена!", "Штанга собрана — дальше только подходы." + when)
        else:
            level = missing[0]
            direction = await ctx.session.get(Direction, level.direction_code)
            a = await ctx.session.scalar(select(Assignment).where(
                Assignment.user_id == ctx.user_id, Assignment.direction_code == level.direction_code,
                Assignment.status == "setup",
            ))
            cards = []
            for done_level in levels:
                if done_level.direction_code not in active:
                    break
                done_direction = await ctx.session.get(Direction, done_level.direction_code)
                done_a = next((x for x in await asg.active_assignments(ctx.session, ctx.user_id)
                               if x.direction_code == done_level.direction_code), None)
                if done_a is not None:
                    cards.append(Card(
                        title=f"{done_direction.emoji} {done_a.level_snapshot['title']}", text=setup_summary(done_a),
                        view=await setup_view(ctx, done_a, done_direction, "done", summary=setup_summary(done_a)),
                    ))
            if a is not None:
                cards.extend(await setup_cards(ctx, a, direction))
                prep_step = a.setup_step == "prep"
            else:
                prep_step = False
                start_setup_action = ctx.button(
                    "Настроить задание", f"start:{level.id}:{level.updated_at.isoformat()}",
                    partial(start_setup, ctx, level), primary=True,
                )
                infos = await level_infos(ctx.session)
                cards.append(Card(
                    title=f"{direction.emoji} {level.title}", text=level.task_text, actions=[start_setup_action],
                    view=SetupView(
                        emoji=direction.emoji, direction=direction.title, title=level.title,
                        level=level.position, difficulty=infos[level.id].difficulty if level.id in infos else 1,
                        state="open", open=start_setup_action,
                    ),
                ))
            for later in missing[1:]:
                later_direction = await ctx.session.get(Direction, later.direction_code)
                cards.append(Card(
                    title=f"{later_direction.emoji} {later.title}", text=later.task_text,
                    view=SetupView(
                        emoji=later_direction.emoji, direction=later_direction.title, title=later.title,
                        level=later.position, difficulty=later.difficulty, state="closed",
                    ),
                ))
            if prep_step:
                label = STEP_LABELS["prep"]
            hero = (
                ("Маленький шаг", "Перед стартом — один простой шаг. Не обязательно, но с ним первая неделя пойдёт легче.")
                if prep_step else
                ("Твои первые задания", "По одному на направление. Раскрой задание и настрой под себя.")
            )
    else:
        raise HabitError("Шаг настройки временно недоступен", 409)
    title, hero_text = hero
    back = None
    if step in PROFILE_STEPS[1:]:
        previous = PROFILE_STEPS[PROFILE_STEPS.index(step) - 1]
        back = ctx.button("Назад", f"back:{step}", partial(onboarding_back, ctx, previous))
    return Screen(
        page="onboarding", title="Настройка программы",
        subtitle=(
            "Настроим три привычки. Ежедневный чек-лист будет приходить в Telegram в выбранное вами местное время."
            if step == "timezone" else None
        ),
        progress=Progress(current=current, total=total),
        hero=HeroOnboarding(
            step=min(current + 1, total + 1), steps=total + 1, label=label, title=title, text=hero_text, back=back,
        ),
        cards=cards,
    )
