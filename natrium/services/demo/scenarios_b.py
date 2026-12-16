"""Демо-сценарии прогрессии (задание B): ускоренный путь, частота ниже цели, слабые недели, слипающаяся привычка,
8-й уровень и поддержание. Все — на `HistoryPlayer`: настоящие сервисы, история задним числом, последний день
последней недели оставлен незакрытым, чтобы ближайший реальный тик запустил событие.

Чтобы у направлений, не участвующих в сценарии, не случился непредусмотренный чек-поинт (две успешные недели подряд),
их недели чередуют успех и промах (`_alternate`).
"""

from datetime import datetime, timedelta

from natrium.services.demo.history import HistoryPlayer
from natrium.services.demo.scenarios import Scenario, _access_through, begin, conclude, register

ACTIVITY_LEVELS = ("walk_20", "walk_30", "strength_mini", "sitting_breaks", "walk_40", "three_activities", "walk_50",
                   "active_weekend")
ACTIVITY_TARGETS = (6, 6, 2, 4, 6, 3, 6, 1)  # цели недели по уровням активности (см. каталог)
OTHER_START = {"nutrition": 6, "sleep": 5}  # неделя 1 «чужих» направлений: успех / промах, дальше чередуются


def _alternate(direction: str, week: int) -> int:
    """Выполнений за неделю `week` (с 1): успех (6) и промах (5) чередуются, у разных направлений — в противофазе."""
    return 6 if (OTHER_START[direction] == 6) == (week % 2 == 1) else 5


def _others(week: int) -> dict[str, int]:
    return {d: _alternate(d, week) for d in ("nutrition", "sleep")}


def _after_close(p: HistoryPlayer, minutes: int = 60) -> datetime:
    """Момент сразу после закрытия последнего закрытого дня (до слота следующего чек-листа)."""
    assert p.last_close_at is not None
    return min(p.last_close_at + timedelta(minutes=minutes), p.now - timedelta(seconds=1))


async def _start(session, user, now, settings, days: int, levels: dict):
    p = await begin(session, user, now, settings)
    cal = p.calendar(days)
    at = p.slot(cal.first) - timedelta(days=1)
    await p.onboard(at, levels=levels, start_date=cal.first)
    await p.grant_covering(at, through=_access_through(now))
    return p, cal


def _week_start(cal, week: int):
    return cal.first + timedelta(days=7 * (week - 1))


# --- 5. Ускоренный путь -------------------------------------------------------------------------------------------

async def prepare_accelerated(session, user, now, settings) -> str:
    levels = {"nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {"already_doing": True}}
    p, cal = await _start(session, user, now, settings, 7, levels)
    # одна неделя: активность на цели (6 из 7), остальные направления ниже цели; последний день не закрыт
    await p.play_week(cal.first, {"activity": 6, "nutrition": 5, "sleep": 4}, close_last=False)
    return await conclude(session, user, ACCELERATED, p, now,
                          "История: 1 неделя, «Прогулка 20 минут» с «Уже делаю это», последний день не закрыт.")


ACCELERATED = register(Scenario(
    "accelerated", "Ускоренный путь",
    "«Прогулка 20 минут» назначена с «Уже делаю это», неделя выполнена на цели (6 из 7), последний день не закрыт: "
    "ускоренный чек-поинт уже после одной недели.",
    "После тика: итог недели 1, затем чек-поинт «Прогулка 20 минут» → «Прогулка 30 минут» (кнопка «Настроить новое "
    "задание»). В карточке нового уровня есть «Уже делаю это»: нажмите её и проживите неделю «Следующим днём».",
    prepare_accelerated,
))


# --- 6. Две успешные недели ниже цели -------------------------------------------------------------------------------

async def prepare_raise_frequency(session, user, now, settings) -> str:
    levels = {"nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {"frequency": 3}}
    p, cal = await _start(session, user, now, settings, 14, levels)
    # своя частота 3 из 7 (цель уровня 6): обе недели выполнены, последний день недели 2 не закрыт
    await p.play_week(_week_start(cal, 1), {"activity": 3, **_others(1)})
    await p.play_week(_week_start(cal, 2), {"activity": 3, **_others(2)}, close_last=False)
    return await conclude(session, user, RAISE_FREQUENCY, p, now,
                          "История: 2 недели на частоте 3 из 7 (цель уровня 6), последний день 2-й недели не закрыт.")


RAISE_FREQUENCY = register(Scenario(
    "raise_frequency", "Две успешные недели ниже цели",
    "«Прогулка 20 минут» выбрана на 3 раза в неделю (цель уровня — 6); две недели подряд выполнены, "
    "последний день недели 2 не закрыт.",
    "После тика: итог недели 2 и предложение поднять частоту с кнопками «4 раза в неделю», «5 раз в неделю» и "
    "«Остаться на 3». Выбранная частота начнёт действовать со следующей недели.",
    prepare_raise_frequency,
))


# --- 7. Две слабые недели ----------------------------------------------------------------------------------------------

async def prepare_low_performance(session, user, now, settings) -> str:
    p, cal = await _start(session, user, now, settings, 14, {
        "nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {}})
    # цель 6: две недели ниже половины цели (2 и 1 из 7), последний день недели 2 не закрыт
    await p.play_week(_week_start(cal, 1), {"activity": 2, **_others(1)})
    await p.play_week(_week_start(cal, 2), {"activity": 1, **_others(2)}, close_last=False)
    return await conclude(session, user, LOW_PERFORMANCE, p, now,
                          "История: 2 недели «Прогулки» ниже половины цели (2 и 1 из 7), последний день не закрыт.")


LOW_PERFORMANCE = register(Scenario(
    "low_performance", "Две слабые недели",
    "«Прогулка 20 минут» две недели подряд ниже половины цели (2 и 1 из 7); последний день недели 2 не закрыт.",
    "После тика: итог недели 2 и предложение для «Прогулки»: снизить частоту (3, 4 или 5 раз), перейти на План Б "
    "или оставить как есть. Любая кнопка меняет задание со следующей недели.",
    prepare_low_performance,
))


# --- 8. Закреплённая привычка с одним «Нет» ---------------------------------------------------------------------------

async def prepare_habit_slipping(session, user, now, settings) -> str:
    levels = {"nutrition.vegetables": {"already_doing": True}, "sleep.wake_window_2h": {}, "activity.walk_20": {}}
    p, cal = await _start(session, user, now, settings, 21, levels)
    others = lambda week: {"sleep": _alternate("sleep", week), "activity": 6 if week % 2 else 5}  # noqa: E731
    # неделя 1: «Овощи» ускоренно (6 из 7) → чек-поинт, карточка «Закупка по списку»
    await p.play_week(cal.first, {"nutrition": 6, **others(1)})
    card = await p.setup_card("nutrition")
    await p.complete_card(_after_close(p), card.id, frequency=1, days=[5])
    # неделя 2: «Закупка» не выполнена (раз в неделю); «Овощи» закреплены → первая проверка привычки, ответ «Нет»
    await p.play_week(_week_start(cal, 2), {"nutrition": 0, **others(2)})
    (check,) = await p.habit_checks(2)
    answered = await p.answer_habit_check(_after_close(p, 120), check.id, "n")
    assert answered.status == "ok" and answered.offer_id is None
    # неделя 3: последний день не закрыт; тик закроет неделю и пришлёт вторую проверку
    await p.play_week(_week_start(cal, 3), {"nutrition": 1, **others(3)}, close_last=False)
    return await conclude(session, user, HABIT_SLIPPING, p, now,
                          "История: 3 недели; «Овощи» закреплены на неделе 1, проверка недели 2 — «Нет», "
                          "последний день недели 3 не закрыт.")


HABIT_SLIPPING = register(Scenario(
    "habit_slipping", "Закреплённая привычка с одним «Нет»",
    "«Овощи» закреплены (ускоренный чек-поинт на неделе 1); в проверке привычки недели 2 уже стоит «Нет»; "
    "последний день недели 3 не закрыт.",
    "После тика: итог недели 3 и проверка привычки с кнопками «Да», «Иногда», «Нет». Ответ «Нет» второй раз подряд "
    "присылает предложение: «Советы» или «Вернуть привычку».",
    prepare_habit_slipping,
))


# --- 9. Направление на 8-м уровне -----------------------------------------------------------------------------------------

async def prepare_level8_maintenance(session, user, now, settings) -> str:
    levels = {"nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {"already_doing": True}}
    p, cal = await _start(session, user, now, settings, 63, levels)
    # недели 1–7: «Уже делаю это» на каждом уровне активности — по одной неделе и настоящему чек-поинту
    for week in range(1, 8):
        workout_types = ("strength", "strength", "other") if ACTIVITY_LEVELS[week - 1] == "three_activities" else ()
        await p.play_week(
            _week_start(cal, week), {"activity": ACTIVITY_TARGETS[week - 1], **_others(week)}, workout_types=workout_types,
        )
        card = await p.setup_card("activity")
        assert card.level_snapshot["key"] == f"activity.{ACTIVITY_LEVELS[week]}"
        await p.complete_card(_after_close(p), card.id, already_doing=week < 7)
    # неделя 8 — первый (обычный) уровень «Активный выходной»: успешная неделя, серия 1; неделя 9 завершит закрепление
    await p.play_week(_week_start(cal, 8), {"activity": 1, **_others(8)})
    await p.play_week(_week_start(cal, 9), {"activity": 1, **_others(9)}, close_last=False)
    return await conclude(session, user, LEVEL8_MAINTENANCE, p, now,
                          "История: 9 недель, активность прошла уровни 1–7 ускоренно, 8-й уровень — вторая неделя, "
                          "последний день не закрыт.")


LEVEL8_MAINTENANCE = register(Scenario(
    "level8_maintenance", "Направление на 8-м уровне",
    "Активность дошла до 8-го уровня («Активный выходной»); одна успешная неделя на нём уже есть, последний день "
    "второй недели не закрыт. Питание и сон идут своим темпом.",
    "После тика: итог недели 9 и чек-поинт 8-го уровня: направление «Активность» пройдено, задание уходит в "
    "поддержание (нового уровня нет). Со следующей недели вместо задания приходит проверка привычек.",
    prepare_level8_maintenance,
))
