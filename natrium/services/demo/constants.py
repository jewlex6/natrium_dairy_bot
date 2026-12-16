"""Константы демо-данных в одном месте."""

from datetime import time

DEMO_TELEGRAM_ID_BASE = 990_000_001  # вымышленные Telegram ID профилей без реального аккаунта
DEMO_TIMEZONE = "Europe/Moscow"
DEMO_CHECKLIST_TIME = time(8, 30)
DEMO_ACCESS_DAYS = 28
DEMO_FUTURE_ACCESS_DAYS = 14  # на реальный «сейчас» доступ активен ещё не меньше стольких дней
NEXT_DAY_STALE_AFTER_MINUTES = 10  # маркер «Следующего дня», не обработанный за это время, снимается

HISTORY_NOTE = "demo: история, в чат не отправлялось"

# Вымышленные демо-профили для `natrium demo-seed`: (сценарий, Telegram ID, имя, username)
SEED_PROFILES: tuple[tuple[str, int, str, str], ...] = (
    ("new_student", DEMO_TELEGRAM_ID_BASE, "Демо Аня", "demo_anya"),
    ("week_close", DEMO_TELEGRAM_ID_BASE + 1, "Демо Борис", "demo_boris"),
    ("expired", DEMO_TELEGRAM_ID_BASE + 2, "Демо Вера", "demo_vera"),
    ("stage_end", DEMO_TELEGRAM_ID_BASE + 3, "Демо Глеб", "demo_gleb"),
)
