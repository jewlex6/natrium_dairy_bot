"""Исходный каталог программы из docs/natrium/brief.md (таблицы «Задания: питание / сон / активность»).

Это сид, а не источник истины: после загрузки каталог живёт в PostgreSQL и правится в админке.
Повторная загрузка (`natrium seed`) не перетирает правки администратора — см. services/catalog.py.

Ключи уровней стабильны и не содержат позицию, чтобы порядок можно было менять.

Как читать частоту (подробнее — в docstring models.catalog.Level):
  daily  + target 6, min_start 3, day_mode any      → «6 из 7 (от 3)»
  daily  + target 4, min_start 2, day_mode workdays → «4 дня в неделю (от 2), расчёт на рабочие дни»
  weekly + target 1, target_choices [1, 2]          → «1 или 2 раза в неделю», человек выбирает цель
  weekly + target 3, rules.composition              → «2 силовые + 1 новая или любимая»
"""

from typing import Any

DIRECTIONS: list[dict[str, Any]] = [
    {"code": "nutrition", "title": "Питание", "emoji": "🥦", "position": 1,
     "description": "От «добавить» к «собрать систему»: овощи и белок, баланс тарелки, напитки, перекусы, организация еды."},
    {"code": "sleep", "title": "Сон", "emoji": "😴", "position": 2,
     "description": "От постоянного времени подъёма к длительности, вечеру без экранов, свету и кофеину."},
    {"code": "activity", "title": "Активность", "emoji": "🚶", "position": 3,
     "description": "Ходьба и движение вне тренировок, силовые два раза в неделю, перерывы в сидении."},
]

# --- параметры, которые человек задаёт на старте уровня -------------------------------------

P_WAKE_WINDOW = {"key": "wake_window_start", "kind": "time", "label": "Начало окна подъёма", "required": True}
P_WAKE_TIME_OPT = {"key": "wake_window_start", "kind": "time", "label": "Обычное время подъёма (для расчёта отбоя)", "required": False}
P_BEDTIME = {"key": "bedtime", "kind": "time", "label": "Своё время отбоя", "required": True}
P_BEDTIME_OPT = {"key": "bedtime", "kind": "time", "label": "Обычное время отбоя", "required": False}


# --- материалы ------------------------------------------------------------------------------

def post(num: int, title: str) -> dict[str, Any]:
    return {"slug": f"post-{num}", "source_type": "telegram_post", "title": title,
            "url": f"https://t.me/natriumcf/{num}", "status": "ready", "role": "deep"}


def podcast(ep: int, video_id: str, title: str, t: int | None = None) -> dict[str, Any]:
    url = f"https://youtu.be/{video_id}" + (f"?t={t}" if t else "")
    return {"slug": f"podcast-{ep}", "source_type": "podcast", "title": f"Подкаст «Спорт и торт», вып. {ep}: {title}",
            "url": url, "status": "ready", "role": "deep"}


def guide(slug: str, title: str) -> dict[str, Any]:
    # Руководство челленджа существует, но в бот его надо перенести карточкой «Как».
    return {"slug": f"guide-{slug}", "source_type": "guide", "title": f"Руководство челленджа: {title}",
            "url": None, "status": "preparing", "role": "how"}


def card(slug: str, title: str, role: str = "how") -> dict[str, Any]:
    return {"slug": f"card-{slug}", "source_type": "card", "title": title, "url": None,
            "status": "preparing", "role": role}


def research(slug: str, title: str, url: str | None = None) -> dict[str, Any]:
    return {"slug": f"research-{slug}", "source_type": "research", "title": title, "url": url,
            "status": "ready" if url else "preparing", "role": "why"}


def video(slug: str, title: str) -> dict[str, Any]:
    return {"slug": f"video-{slug}", "source_type": "video", "title": title, "url": None,
            "status": "preparing", "role": "how"}


def template(slug: str, title: str) -> dict[str, Any]:
    return {"slug": f"template-{slug}", "source_type": "template", "title": title, "url": None,
            "status": "preparing", "role": "how"}


# Общие шаблоны частоты
DAILY_6 = {"cadence": "daily", "target_per_week": 6, "target_choices": None, "min_start_per_week": 3, "day_mode": "any"}
DAILY_5 = {"cadence": "daily", "target_per_week": 5, "target_choices": None, "min_start_per_week": 3, "day_mode": "any"}
WEEKLY_1_OR_2 = {"cadence": "weekly", "target_per_week": 1, "target_choices": [1, 2], "min_start_per_week": None, "day_mode": "pick_days"}

WALK_RULES = {"can_split_min_minutes": 10}
TREND_NOTE = "Тем, кто тренируется по программе в Тренде, засчитываются любые силовые тренировки."
MEDICAL_WARNING = "Если есть заболевания или ограничения, обсуди этот уровень с врачом."

LEVELS: list[dict[str, Any]] = [
    # ======================= ПИТАНИЕ =======================
    {
        "key": "nutrition.vegetables", "direction_code": "nutrition", "position": 1,
        "title": "Овощи в 2 приёма пищи",
        "task_text": "Овощи: порция размером с кулак в 2 приёмах пищи",
        "checklist_template": "Овощи в 2 приёма пищи",
        **DAILY_6,
        "plan_b_text": "Овощи в 1 приём", "plan_b_target_per_week": None,
        "why_text": "Клетчатка и сытость. Начинаем с того, что добавить, а не убрать.",
        "materials_text": "Руководство, нед. 1; пост про витамины в свежих и замороженных овощах; подкаст, вып. 3",
        "prep_step_text": "Решить, в какие два приёма пищи добавить овощи, и купить их на 2–3 дня.",
        "materials": [
            guide("week-1", "неделя 1, 5 советов про овощи"),
            post(3262, "Витамины в свежих и замороженных овощах"),
            podcast(3, "aEkzZvVy9nM", "активность, вред ограничений, простой подход к питанию"),
        ],
    },
    {
        "key": "nutrition.shopping", "direction_code": "nutrition", "position": 2,
        "title": "Закупка по списку",
        "task_text": "Закупка по списку: овощи и белок на неделю за 1–2 похода",
        "checklist_template": "Закупка по списку",
        **WEEKLY_1_OR_2,
        "plan_b_text": "Список и закупка только овощей", "plan_b_target_per_week": None,
        "why_text": "Едят то, что есть дома. Меньше спонтанной еды.",
        "materials_text": "Руководство, мини-челлендж нед. 1; подкаст, вып. 18: как всё успеть; нужен шаблон списка покупок",
        "prep_step_text": "Составить шаблон списка покупок: овощи и белок на неделю.",
        "rules": {"weekly_hint": "Выбери день, но если получится раньше или в другой день, просто отметь в чек-листе."},
        "materials": [
            guide("challenge-week-1", "мини-челлендж недели 1"),
            podcast(18, "51bnk2cnThA", "как всё успеть"),
            template("shopping-list", "Шаблон списка покупок (PDF или картинка)"),
        ],
    },
    {
        "key": "nutrition.protein", "direction_code": "nutrition", "position": 3,
        "title": "Белок в каждом приёме пищи",
        "task_text": "Белок: порция размером с ладонь в каждом основном приёме пищи",
        "checklist_template": "Белок в каждом основном приёме пищи",
        **DAILY_6,
        "plan_b_text": "Белок в 2 приёмах", "plan_b_target_per_week": None,
        "why_text": "Сытость, ровная энергия, восстановление мышц.",
        "materials_text": "Руководство, нед. 2 и список продуктов; подкаст, вып. 8: мифы и «котлета в супе»; нужна карточка «сколько белка и где взять»",
        "prep_step_text": "Выбрать 3 источника белка из списка продуктов, которые точно будут дома.",
        "materials": [
            guide("week-2", "неделя 2 и список продуктов"),
            podcast(8, "qhvYDTLAscs", "мифы и «котлета в супе»"),
            card("protein-sources", "Сколько белка и где взять"),
        ],
    },
    {
        "key": "nutrition.plate", "direction_code": "nutrition", "position": 4,
        "title": "Метод тарелки в 2 приёма",
        "task_text": "Метод тарелки в 2 приёмах: ½ овощи, ¼ белок, ¼ углеводы, немного жира",
        "checklist_template": "Метод тарелки в 2 приёма",
        **DAILY_6,
        "plan_b_text": "Метод тарелки в 1 приём", "plan_b_target_per_week": None,
        "why_text": "Баланс без подсчёта калорий.",
        "materials_text": "Руководство, нед. 3; пост: нужно ли считать калории; подкаст, вып. 2",
        "prep_step_text": "Сфотографировать одну свою тарелку и прикинуть, чего в ней не хватает до схемы.",
        "materials": [
            guide("week-3", "неделя 3, метод тарелки"),
            post(3016, "Нужно ли считать калории"),
            podcast(2, "G-YcQfnWor0", "калории: кому считать, кому нет"),
        ],
    },
    {
        "key": "nutrition.water", "direction_code": "nutrition", "position": 5,
        "title": "Вода к каждому приёму пищи",
        "task_text": "Вода: стакан к каждому приёму пищи, бутылка с собой",
        "checklist_template": "Вода к каждому приёму пищи",
        **DAILY_6,
        "plan_b_text": "Бутылка воды на виду весь день", "plan_b_target_per_week": None,
        "why_text": "Пищеварение, энергия, меньше жажды, принятой за голод.",
        "materials_text": "Руководство, нед. 4; подкаст, вып. 5: что и сколько пить; пост про энергетики",
        "prep_step_text": "Найти бутылку для воды и положить её туда, где она будет на виду.",
        "materials": [
            guide("week-4", "неделя 4, вода"),
            podcast(5, "9jb2eaDO3Mg", "что и сколько пить"),
            post(3196, "Энергетики"),
        ],
    },
    {
        "key": "nutrition.snack_formula", "direction_code": "nutrition", "position": 6,
        "title": "Перекус по формуле",
        "task_text": "Перекус по формуле: белок + жир или углеводы вместо сладкого и снеков",
        "checklist_template": "Перекус по формуле",
        **DAILY_6,
        "plan_b_text": "Один перекус в день по формуле", "plan_b_target_per_week": None,
        "why_text": "Ровная энергия, меньше тяги к сладкому.",
        "materials_text": "Руководство: перекусы, сахар, комбинации; пост: добавленный сахар; пост: сахарозаменители",
        "prep_step_text": "Выбрать 2–3 перекуса по формуле и положить их дома и на работе.",
        "materials": [
            guide("snacks", "перекусы, сахар, комбинации"),
            post(3182, "Добавленный сахар"),
            post(3300, "Сахарозаменители"),
            card("snacks-10", "10 перекусов по формуле"),
        ],
    },
    {
        "key": "nutrition.meal_prep", "direction_code": "nutrition", "position": 7,
        "title": "Заготовки еды",
        "task_text": "Заготовки: приготовить или нарезать еду на 2–3 дня вперёд",
        "checklist_template": "Заготовки еды на 2–3 дня",
        **WEEKLY_1_OR_2,
        "plan_b_text": "Нарезать овощи на 2 дня", "plan_b_target_per_week": None,
        "why_text": "Меньше решений в загруженные дни.",
        "materials_text": "Руководство: «нарежь один раз»; подкаст, вып. 18; нужна карточка с идеями заготовок",
        "prep_step_text": "Выбрать день заготовок и 2 блюда, которые выдержат 2–3 дня в холодильнике.",
        "rules": {
            "weekly_hint": "Выбери день, но если получится раньше или в другой день, просто отметь в чек-листе.",
            "alternatives": ["Сладкие напитки заменить водой или напитками без сахара",
                             "15+ разных продуктов за день, 3 раза в неделю"],
        },
        "materials": [
            guide("cut-once", "«нарежь один раз»"),
            podcast(18, "51bnk2cnThA", "как всё успеть"),
            card("meal-prep-ideas", "Идеи заготовок"),
        ],
    },
    {
        "key": "nutrition.mindful_eating", "direction_code": "nutrition", "position": 8,
        "title": "Осознанная еда",
        "task_text": "Осознанная еда: один приём пищи в день без экрана, не меньше 15 минут",
        "checklist_template": "Один приём пищи без экрана, 15+ минут",
        **DAILY_5,
        "plan_b_text": "10 минут без экрана", "plan_b_target_per_week": None,
        "why_text": "Лучше слышны голод и сытость, меньше еды на стрессе.",
        "materials_text": "Подкаст, вып. 17: интуитивное питание; вып. 15: стресс; нужна карточка",
        "prep_step_text": "Выбрать приём пищи, который удобнее всего проводить без экрана.",
        "rules": {"alternatives": ["Сладкие напитки заменить водой или напитками без сахара",
                                   "15+ разных продуктов за день, 3 раза в неделю"]},
        "materials": [
            podcast(17, "q_owxn5oOe0", "интуитивное питание и пищевые привычки"),
            podcast(15, "7qL51PmX2BQ", "стресс: что это и как с ним жить"),
            card("mindful-eating", "Осознанная еда"),
        ],
    },
    # ======================= СОН =======================
    {
        "key": "sleep.wake_window_2h", "direction_code": "sleep", "position": 1,
        "title": "Подъём в окне 2 часа",
        "task_text": "Подъём в своём окне 2 часа, включая выходные (например, 7:00–9:00)",
        "checklist_template": "Сегодня утром: подъём в окне {wake_window}",
        **DAILY_6, "report_scope": "night",
        "plan_b_text": "Окно 3 часа", "plan_b_target_per_week": None,
        "why_text": "Постоянный подъём держит ритм всего дня.",
        "materials_text": "Руководство, нед. 1; подкаст, вып. 11: зачем спим, сколько надо, какие мы птицы; нужна карточка",
        "prep_step_text": "Поставить будильник на начало своего окна подъёма на все 7 дней.",
        "required_params": [P_WAKE_WINDOW],
        "rules": {"wake_window_minutes": 120, "plan_b_wake_window_minutes": 180},
        "materials": [
            guide("week-1-sleep", "неделя 1, подъём"),
            podcast(11, "3Kxj6vn507U", "зачем спим, сколько надо, какие мы птицы"),
            card("wake-window", "Окно подъёма"),
        ],
    },
    {
        "key": "sleep.duration_7h", "direction_code": "sleep", "position": 2,
        "title": "Сон 7+ часов",
        "task_text": "Прошлой ночью сон 7+ часов: лечь так, чтобы до подъёма было 7,5 часа",
        "checklist_template": "Прошлой ночью: сон 7+ часов",
        **DAILY_6, "report_scope": "night",
        "plan_b_text": "6,5+ часа", "plan_b_target_per_week": None,
        "why_text": "Сон влияет на аппетит, настроение и восстановление. Поздний отбой связан с риском тревожности и депрессии.",
        "materials_text": "Руководство, нед. 2 и исследование оттуда (PMID 38763081); подкаст, вып. 11",
        "prep_step_text": "Поставить напоминание на отбой за 7,5 часа до подъёма.",
        "required_params": [P_WAKE_TIME_OPT],
        "rules": {"sleep_hours": 7, "bedtime_offset_minutes": 450, "plan_b_sleep_hours": 6.5},
        "materials": [
            guide("week-2-sleep", "неделя 2, длительность сна"),
            research("pmid-38763081", "Исследование о позднем отбое (PMID 38763081)", "https://pubmed.ncbi.nlm.nih.gov/38763081/"),
            podcast(11, "3Kxj6vn507U", "зачем спим, сколько надо, какие мы птицы"),
        ],
    },
    {
        "key": "sleep.no_screens_30", "direction_code": "sleep", "position": 3,
        "title": "Без экранов за 30 минут до сна",
        "task_text": "Без экранов за 30 минут до сна",
        "checklist_template": "Прошлой ночью: без экранов за 30 минут до сна",
        **DAILY_5, "report_scope": "night",
        "plan_b_text": "15 минут", "plan_b_target_per_week": None,
        "why_text": "Лента и сообщения перед сном отодвигают отбой и мешают уснуть.",
        "materials_text": "Руководство, мини-челлендж нед. 2; нужна карточка «чем заняться вместо телефона»",
        "prep_step_text": "Выбрать, где телефон будет заряжаться ночью — не у кровати.",
        "required_params": [P_BEDTIME_OPT],
        "rules": {"screen_free_minutes": 30, "plan_b_screen_free_minutes": 15},
        "materials": [
            guide("challenge-week-2", "мини-челлендж недели 2"),
            card("instead-of-phone", "Чем заняться вместо телефона"),
        ],
    },
    {
        "key": "sleep.wake_window_1h", "direction_code": "sleep", "position": 4,
        "title": "Подъём в окне 1 час",
        "task_text": "Подъём в окне 1 час",
        "checklist_template": "Сегодня утром: подъём в окне {wake_window}",
        **DAILY_6, "report_scope": "night",
        "plan_b_text": "Вернуть окно 2 часа", "plan_b_target_per_week": None,
        "why_text": "Чем ровнее подъём, тем легче засыпать вечером.",
        "materials_text": "Подкаст, вып. 37 с Евгением Богачевым, фрагмент «Сон, добавки и режим дня»",
        "prep_step_text": "Сузить окно подъёма: выбрать час, в который удобно вставать и в выходные.",
        "required_params": [P_WAKE_WINDOW],
        "rules": {"wake_window_minutes": 60, "plan_b_wake_window_minutes": 120},
        "materials": [
            podcast(37, "4zRWPdjjGTQ", "Евгений Богачев, фрагмент «Сон, добавки и режим дня»", t=1587),
            card("wake-window", "Окно подъёма"),
        ],
    },
    {
        "key": "sleep.morning_daylight", "direction_code": "sleep", "position": 5,
        "title": "Дневной свет утром",
        "task_text": "Дневной свет 10+ минут в первые 2 часа после подъёма",
        "checklist_template": "Дневной свет 10+ минут утром",
        **DAILY_5, "report_scope": "day",
        "plan_b_text": "5 минут у окна", "plan_b_target_per_week": None,
        "why_text": "Утренний свет настраивает внутренние часы и помогает раньше засыпать. Можно совместить с дорогой или прогулкой.",
        "materials_text": "Материала нет, нужна карточка",
        "prep_step_text": "Придумать, как совместить утренний свет с дорогой или прогулкой.",
        "rules": {"daylight_minutes": 10, "within_minutes_after_wake": 120, "plan_b_daylight_minutes": 5},
        "materials": [card("morning-light", "Утренний свет")],
    },
    {
        "key": "sleep.consistent_bedtime", "direction_code": "sleep", "position": 6,
        "title": "Отбой в одно время",
        "task_text": "Прошлой ночью отбой в своё время ±30 минут",
        "checklist_template": "Прошлой ночью: отбой в {bedtime} ±30 минут",
        **DAILY_6, "report_scope": "night",
        "plan_b_text": "±1 час", "plan_b_target_per_week": None,
        "why_text": "Вместе с подъёмом даёт устойчивый режим.",
        "materials_text": "Руководство, нед. 4; нужна карточка «как ложиться раньше»",
        "prep_step_text": "Поставить будильник на отбой.",
        "required_params": [P_BEDTIME],
        "rules": {"bedtime_tolerance_minutes": 30, "plan_b_bedtime_tolerance_minutes": 60},
        "materials": [
            guide("week-4-sleep", "неделя 4, отбой"),
            card("earlier-bedtime", "Как ложиться раньше"),
        ],
    },
    {
        "key": "sleep.caffeine_cutoff", "direction_code": "sleep", "position": 7,
        "title": "Кофеин до 14:00",
        "task_text": "Кофеин не позже 14:00 (или за 8 часов до сна)",
        "checklist_template": "Кофеин не позже 14:00",
        **DAILY_6, "report_scope": "day",
        "plan_b_text": "Не позже 16:00", "plan_b_target_per_week": None,
        "why_text": "Кофеин действует часами и мешает глубокому сну.",
        "materials_text": "Пост про кофе; пост про энергетики; подкаст, вып. 6: кофе, энергетики, алкоголь",
        "prep_step_text": "Решить, чем заменить послеобеденный кофе.",
        "required_params": [P_BEDTIME_OPT],
        "rules": {"cutoff_time": "14:00", "or_hours_before_bed": 8, "plan_b_cutoff_time": "16:00"},
        "materials": [
            post(3140, "Кофе"),
            post(3196, "Энергетики"),
            podcast(6, "MIYX0e4B_fY", "кофе, энергетики, алкоголь"),
        ],
    },
    {
        "key": "sleep.evening_ritual", "direction_code": "sleep", "position": 8,
        "title": "Вечерний ритуал",
        "task_text": "Вечерний ритуал: 60 минут без экранов, проветрить спальню, приглушить свет",
        "checklist_template": "Прошлой ночью: вечерний ритуал",
        **DAILY_5, "report_scope": "night",
        "plan_b_text": "2 шага из 3", "plan_b_target_per_week": None,
        "why_text": "Одинаковый вечер становится сигналом «пора спать».",
        "materials_text": "Пост про алкоголь (алкоголь и сон); подкаст, вып. 15: стресс; нужна карточка",
        "prep_step_text": "Записать свои три шага ритуала и время, когда он начинается.",
        "rules": {
            "steps": ["60 минут без экранов", "проветрить спальню", "приглушить свет"],
            "plan_b_steps_required": 2,
            "alternatives": ["Последний плотный приём пищи за 2–3 часа до сна"],
        },
        "materials": [
            post(3156, "Алкоголь и сон"),
            podcast(15, "7qL51PmX2BQ", "стресс: что это и как с ним жить"),
            card("evening-ritual", "Вечерний ритуал"),
        ],
    },
    # ======================= АКТИВНОСТЬ =======================
    {
        "key": "activity.walk_20", "direction_code": "activity", "position": 1,
        "title": "Прогулка 20 минут",
        "task_text": "Прогулка 20 минут",
        "checklist_template": "Прогулка 20 минут",
        **DAILY_6,
        "plan_b_text": "10 минут", "plan_b_target_per_week": None,
        "why_text": "Повседневное движение влияет на расход энергии сильнее, чем тренировки, и улучшает настроение.",
        "materials_text": "Руководство, нед. 1; пост: из чего складывается расход энергии; подкаст, вып. 24: активность и ментальное здоровье",
        "prep_step_text": "Выбрать маршрут прогулки.",
        "rules": {**WALK_RULES, "walk_minutes": 20, "plan_b_walk_minutes": 10},
        "materials": [
            guide("week-1-activity", "неделя 1, прогулки"),
            post(3040, "Из чего складывается расход энергии"),
            podcast(24, "9su8CiQIwFI", "физическая активность и ментальное здоровье"),
        ],
    },
    {
        "key": "activity.walk_30", "direction_code": "activity", "position": 2,
        "title": "Прогулка 30 минут",
        "task_text": "Прогулка 30 минут",
        "checklist_template": "Прогулка 30 минут",
        **DAILY_6,
        "plan_b_text": "20 минут", "plan_b_target_per_week": None,
        "why_text": "Совет: часть прогулки после еды. 15 минут ходьбы после еды снижают сахар в крови на 22%.",
        "materials_text": "Руководство, нед. 2 (PMID 30387144); подкаст, вып. 3",
        "prep_step_text": "Выбрать приём пищи, после которого удобно пройтись 15 минут.",
        "rules": {**WALK_RULES, "walk_minutes": 30, "plan_b_walk_minutes": 20},
        "materials": [
            guide("week-2-activity", "неделя 2, прогулка после еды"),
            research("pmid-30387144", "Ходьба после еды и сахар в крови (PMID 30387144)", "https://pubmed.ncbi.nlm.nih.gov/30387144/"),
            podcast(3, "aEkzZvVy9nM", "активность, вред ограничений, простой подход к питанию"),
        ],
    },
    {
        "key": "activity.strength_mini", "direction_code": "activity", "position": 3,
        "title": "Силовая мини-тренировка",
        "task_text": "Силовая мини-тренировка 15–20 минут",
        "checklist_template": "Силовая мини-тренировка 15–20 минут",
        "cadence": "weekly", "target_per_week": 2, "target_choices": None, "min_start_per_week": None, "day_mode": "pick_days",
        "plan_b_text": "1 раз в неделю", "plan_b_target_per_week": 1,
        "why_text": "После 30 лет теряется 0,8–1% мышц в год. Мышцы держат силу, кости и самостоятельность в старости.",
        "materials_text": "Руководство: мышцы и долголетие; подкаст, вып. 16: тренировки и жизнь; пост про крепатуру; нужны 2–3 видеокомплекса",
        "prep_step_text": "Выбрать два дня и место для тренировки.",
        "rules": {"trend_strength_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING,
                  "weekly_hint": "Выбери дни, но если получится раньше или в другой день, просто отметь в чек-листе."},
        "materials": [
            guide("muscles-longevity", "мышцы и долголетие"),
            podcast(16, "-XJyJZ_uFpg", "тренировки и их влияние на жизнь"),
            podcast(4, "Rhb9SKjnBDs", "питание до и после тренировок"),
            post(3280, "Крепатура"),
            video("strength-home", "2–3 силовых комплекса по 15–20 минут без инвентаря"),
        ],
    },
    {
        "key": "activity.sitting_breaks", "direction_code": "activity", "position": 4,
        "title": "Перерывы в сидении",
        "task_text": "Перерывы в сидении: каждый час сидения — 2–3 минуты движения",
        "checklist_template": "Перерывы в сидении каждый час",
        "cadence": "daily", "target_per_week": 4, "target_choices": None, "min_start_per_week": 2, "day_mode": "workdays",
        "plan_b_text": "3 перерыва за день", "plan_b_target_per_week": None,
        "why_text": "Долгое сидение вредно даже тем, кто тренируется.",
        "materials_text": "Подкаст, вып. 27: гиподинамия, врач Григорий Жежа; нужна карточка «5 движений у стола»",
        "prep_step_text": "Поставить напоминание о перерыве раз в час на рабочее время.",
        "rules": {"default_days": [0, 1, 2, 3, 4], "break_minutes": "2–3"},
        "materials": [
            podcast(27, "sO5gOhhq9lc", "гиподинамия, врач Григорий Жежа"),
            podcast(28, "yw43bkB_lVM", "врач Григорий Жежа: обувь, что укреплять, БАДы"),
            card("desk-moves", "5 движений у стола"),
        ],
    },
    {
        "key": "activity.walk_40", "direction_code": "activity", "position": 5,
        "title": "Прогулка 40 минут",
        "task_text": "Прогулка 40 минут",
        "checklist_template": "Прогулка 40 минут",
        **DAILY_6,
        "plan_b_text": "30 минут", "plan_b_target_per_week": None,
        "why_text": "40 минут в день почти закрывают верхнюю границу рекомендации ВОЗ.",
        "materials_text": "Руководство, нед. 3; подкаст, вып. 14: фитнес-гаджеты",
        "prep_step_text": "Найти новый маршрут на 40 минут.",
        "rules": {**WALK_RULES, "walk_minutes": 40, "plan_b_walk_minutes": 30},
        "materials": [
            guide("week-3-activity", "неделя 3, прогулки"),
            podcast(14, "hYUb5u4q7o8", "фитнес-гаджеты: помогают или мешают"),
        ],
    },
    {
        "key": "activity.three_activities", "direction_code": "activity", "position": 6,
        "title": "3 активности в неделю",
        "task_text": "3 активности в неделю: 2 силовые + 1 новая или любимая (бассейн, велосипед, танцы, игра)",
        "checklist_template": "Активность: силовая или новая/любимая",
        "cadence": "weekly", "target_per_week": 3, "target_choices": None, "min_start_per_week": None, "day_mode": "pick_days",
        "plan_b_text": "2 активности", "plan_b_target_per_week": 2,
        "why_text": "Силовые 2 раза в неделю — рекомендация ВОЗ. Новая активность держит интерес.",
        "materials_text": "Руководство, мини-челлендж нед. 3; пост про растяжку; подкаст, вып. 39: мифы о тренировках",
        "prep_step_text": "Выбрать третью активность и найти, где и когда ей заняться.",
        "rules": {
            "composition": [
                {"kind": "strength", "count": 2, "label": "Силовая"},
                {"kind": "other", "count": 1, "label": "Новая или любимая активность"},
            ],
            "trend_strength_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING,
            "weekly_hint": "Выбери дни, но если получится раньше или в другой день, просто отметь в чек-листе.",
        },
        "materials": [
            guide("challenge-week-3", "мини-челлендж недели 3"),
            post(3288, "Растяжка"),
            podcast(39, "G7lUmBwgU1o", "мифы: тренировки каждый день, «жир после 40 минут», еда после шести"),
            podcast(4, "Rhb9SKjnBDs", "питание до и после тренировок"),
            video("strength-home", "2–3 силовых комплекса по 15–20 минут без инвентаря"),
        ],
    },
    {
        "key": "activity.walk_50", "direction_code": "activity", "position": 7,
        "title": "Прогулка 50 минут",
        "task_text": "Прогулка 50 минут или 8 000+ шагов",
        "checklist_template": "Прогулка 50 минут или 8 000+ шагов",
        **DAILY_6,
        "plan_b_text": "40 минут", "plan_b_target_per_week": None,
        "why_text": "Уровень челленджа нед. 4: активность становится частью дня.",
        "materials_text": "Руководство, нед. 4",
        "prep_step_text": "Решить, какую часть прогулки можно встроить в дорогу.",
        "rules": {**WALK_RULES, "walk_minutes": 50, "steps_alternative": 8000, "plan_b_walk_minutes": 40},
        "materials": [
            guide("week-4-activity", "неделя 4, активность"),
            podcast(14, "hYUb5u4q7o8", "фитнес-гаджеты: помогают или мешают"),
        ],
    },
    {
        "key": "activity.active_weekend", "direction_code": "activity", "position": 8,
        "title": "Активный выходной",
        "task_text": "Активный выходной: 60+ минут движения на природе или в спорте, можно с близкими",
        "checklist_template": "Активный выходной: 60+ минут движения",
        "cadence": "weekly", "target_per_week": 1, "target_choices": None, "min_start_per_week": None, "day_mode": "pick_days",
        "plan_b_text": "40 минут", "plan_b_target_per_week": None,
        "why_text": "Отдых через движение и время с людьми. Изоляция вредит здоровью как до 15 сигарет в день.",
        "materials_text": "Руководство: сообщество и здоровье; нужна карточка с идеями",
        "prep_step_text": "Выбрать день, занятие и с кем его провести.",
        "rules": {"active_minutes": 60, "plan_b_active_minutes": 40,
                  "weekly_hint": "Выбери день, но если получится раньше или в другой день, просто отметь в чек-листе."},
        "materials": [
            guide("community", "сообщество и здоровье"),
            card("active-weekend-ideas", "Идеи для активного выходного"),
        ],
    },
]

# Материалы «Библиотеки», не привязанные к уровню.
LIBRARY: list[dict[str, Any]] = [
    {**post(3077, "Цельные продукты"), "topic": "nutrition", "role": "library"},
    {**post(3053, "Регулярное питание"), "topic": "nutrition", "role": "library"},
    {**post(3111, "Еда до и после тренировки"), "topic": "activity", "role": "library"},
    {**post(3028, "Тренировки в жару"), "topic": "activity", "role": "library"},
    {**post(3236, "«Закисление» мышц"), "topic": "activity", "role": "library"},
    {**post(3308, "Дефицит витаминов"), "topic": "nutrition", "role": "library"},
    {**post(3331, "Витамин D"), "topic": "nutrition", "role": "library"},
    {**post(3349, "Омега-3"), "topic": "nutrition", "role": "library"},
    {**post(3092, "Разнообразие продуктов"), "topic": "nutrition", "role": "library"},
    {**podcast(1, "g1lnFw3epvU", "наш подход к питанию и откуда берутся рекомендации"), "topic": "onboarding", "role": "onboarding"},
    {**podcast(13, "VpTu1Eit7UQ", "что такое привычки и как они формируются"), "topic": "habits", "role": "onboarding"},
    {**podcast(9, "FAdnSw8Orwk", "добавки, витамины, минералы"), "topic": "nutrition", "role": "library"},
    {**podcast(12, "zt7kD8sY4ZE", "вредные привычки и как от них избавиться"), "topic": "habits", "role": "library"},
    {**podcast(22, "xk5FjzDWues", "режим в отпуске, на каникулах и в праздники"), "topic": "habits", "role": "library"},
    {**podcast(40, "ooagM1sLaRg", "массаж, растяжка, боль"), "topic": "activity", "role": "library"},
    {**research("lally-2010", "Lally et al., 2010 — как формируются привычки", "https://doi.org/10.1002/ejsp.674"), "topic": "habits", "role": "onboarding"},
    {**card("after-skip", "Что делать после пропуска"), "topic": "habits", "role": "library"},
    {**card("how-habit-works", "Как работает привычка"), "topic": "habits", "role": "onboarding"},
]


# --- этап 03: тема (track) уровня ----------------------------------------------------------------
# Уровни с одинаковым track — версии одного задания: новая версия ЗАМЕНЯЕТ старую (усложнение).
# Уровень с другим track закрепляет прежнее задание как привычку. Без track действует ключ уровня.
LEVEL_TRACKS: dict[str, str] = {
    "sleep.wake_window_2h": "wake", "sleep.wake_window_1h": "wake",
    "sleep.no_screens_30": "evening_screens", "sleep.evening_ritual": "evening_screens",
    "activity.walk_20": "walk", "activity.walk_30": "walk", "activity.walk_40": "walk", "activity.walk_50": "walk",
    "activity.strength_mini": "strength", "activity.three_activities": "strength",
}
# Сложность по позиции уровня внутри направления (1 «Разминка» … 5 «Нереально»); позиции больше 8 — 5.
DIFFICULTY_BY_POSITION = (1, 1, 2, 2, 3, 3, 4, 5)
for _level in LEVELS:
    _level["difficulty"] = DIFFICULTY_BY_POSITION[_level["position"] - 1] if _level["position"] <= 8 else 5
for _level in LEVELS:
    _level["rules"] = {**(_level.get("rules") or {}), "track": LEVEL_TRACKS.get(_level["key"], _level["key"])}

# --- этап 03: 16 мини-челленджей недели (brief.md, «Мини-челлендж недели») -----------------------
MINI_CHALLENGES: list[dict[str, Any]] = [
    {"key": f"challenge.{pos:02d}", "position": pos, "text": text}
    for pos, text in enumerate([
        "Спланировать, сколько овощей нужно на неделю, и купить за 1–2 раза.",
        "Выключить все гаджеты за час до сна хотя бы 3 вечера.",
        "Попробовать новый вид физической активности.",
        "Съесть 15+ разных продуктов за один день.",
        "Приготовить новое овощное блюдо.",
        "Прогуляться с кем-то из близких или друзей.",
        "Лечь на 30 минут раньше 2 вечера подряд.",
        "Попробовать новый источник белка из списка продуктов.",
        "День без сладких напитков.",
        "10 000 шагов за один день.",
        "Всю неделю подниматься по лестнице вместо лифта.",
        "Перечитать и обновить свои цели.",
        "3 раза за неделю поужинать за 3 часа до сна.",
        "Приготовить завтрак с двумя источниками белка.",
        "Провести в выходной час на свежем воздухе без телефона.",
        "Написать себе, что изменилось с начала программы.",
    ], start=1)
]
