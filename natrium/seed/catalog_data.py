"""Каталог программы от 20 декабря 2026 года.

Это сид, а не источник истины: после загрузки каталог живёт в PostgreSQL и правится в админке.
Повторная загрузка (`natrium seed`) не перетирает правки администратора — см. services/catalog.py.

Ключи уровней стабильны и не содержат позицию, чтобы порядок можно было менять.

Как читать частоту (подробнее — в docstring models.catalog.Level):
  daily  + target 6, min_start 3, day_mode any      → «6 из 7 (от 3)»
  daily  + target 4, min_start 2, day_mode workdays → «4 дня в неделю (от 2), расчёт на рабочие дни»
  weekly + target 1, target_choices [1, 2]          → «1 или 2 раза в неделю», человек выбирает цель
  weekly + target 4, target_choices [4, 5], min_start 3 → «2 силовые + 2–3 дополнительные»
"""

from typing import Any

DIRECTIONS: list[dict[str, Any]] = [
    {"code": "nutrition", "title": "Питание", "emoji": "🥦", "position": 1,
     "description": "Овощи, белок и жиры, метод тарелки, вода, заготовки и пищевой дневник."},
    {"code": "sleep", "title": "Сон", "emoji": "😴", "position": 2,
     "description": "От постоянного времени подъёма к длительности, вечеру без экранов, свету и постоянному расписанию."},
    {"code": "activity", "title": "Активность", "emoji": "🚶", "position": 3,
     "description": "Ходьба, силовые и дополнительные тренировки."},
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
TREND_NOTE = "Тем, кто тренируется по программе в Тренде, её тренировки засчитываются в силовые и дополнительные."
MEDICAL_WARNING = "Если есть заболевания или ограничения, обсуди этот уровень с врачом."

LEVELS: list[dict[str, Any]] = [
    # nutrition
    {
        "key": "nutrition.vegetables", "direction_code": "nutrition", "position": 1,
        "title": "2–3 порции овощей в день",
        "task_text": "Овощи: 2–3 порции в день (порция — с кулак)",
        "checklist_template": "Овощи: 2–3 порции в день (порция — с кулак)",
        **DAILY_6,
        "plan_b_text": "1 порция в день", "plan_b_target_per_week": None,
        "why_text": "Клетчатка, сытость, витамины. Начинаем с того, что добавить, а не убрать.",
        "materials_text": "Руководство, нед. 1; посты про витамины и разнообразие; подкаст, вып. 3",
        "prep_step_text": "Спланировать овощи на неделю и составить список покупок.",
        "materials": [
            guide("week-1", "неделя 1, 5 советов про овощи"),
            post(3262, "Витамины в свежих и замороженных овощах"),
            post(3092, "Разнообразие продуктов"),
            podcast(3, "aEkzZvVy9nM", "активность, вред ограничений, простой подход к питанию"),
        ],
    },
    {
        "key": "nutrition.protein", "direction_code": "nutrition", "position": 2,
        "title": "2–3 порции белка в день",
        "task_text": "Белок: 2–3 порции в день (порция — с ладонь)",
        "checklist_template": "Белок: 2–3 порции в день (порция — с ладонь)",
        **DAILY_6,
        "plan_b_text": "1 порция в день", "plan_b_target_per_week": None,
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
        "key": "nutrition.fats", "direction_code": "nutrition", "position": 3,
        "title": "Полезные жиры",
        "task_text": "Порция полезного жира (с большой палец) к основным приёмам пищи, если белок нежирный",
        "checklist_template": "Порция полезного жира (с большой палец) к основным приёмам пищи, если белок нежирный",
        **DAILY_6,
        "plan_b_text": "Жир в 1 приём", "plan_b_target_per_week": None,
        "why_text": "Жиры нужны для усвоения витаминов A, D, E, K, работы гормонов и мозга, дольше держат сытость.",
        "materials_text": "Руководство: макронутриенты; пост про омега-3; нужна карточка",
        "prep_step_text": "Выбрать источники полезных жиров и составить список покупок.",
        "rules": {},
        "materials": [
            guide("macronutrients", "Макронутриенты и список здоровых жиров"),
            post(3349, "Омега-3"),
            card("healthy-fats", "Какие жиры и сколько"),
        ],
    },
    {
        "key": "nutrition.plate", "direction_code": "nutrition", "position": 4,
        "title": "Метод тарелки 2–3 раза в день",
        "task_text": "Метод тарелки в основных приёмах пищи, 2–3 раза в день: ½ овощи, ¼ белок, ¼ углеводы, немного жира",
        "checklist_template": "Метод тарелки 2–3 раза в день: ½ овощи, ¼ белок, ¼ углеводы, немного жира",
        **DAILY_6,
        "plan_b_text": "Метод тарелки в 1 приём", "plan_b_target_per_week": None,
        "why_text": "Собирает уровни 1–3 в одну тарелку. Баланс без подсчёта калорий.",
        "materials_text": "Руководство, нед. 3; пост: нужно ли считать калории; подкаст, вып. 2; нужны рецепты",
        "prep_step_text": "Сфотографировать одну свою тарелку и прикинуть, чего в ней не хватает до схемы.",
        "materials": [
            guide("week-3", "неделя 3, метод тарелки"),
            post(3016, "Нужно ли считать калории"),
            podcast(2, "G-YcQfnWor0", "калории: кому считать, кому нет"),
            card("plate-recipes", "Рецепты по методу тарелки"),
        ],
    },
    {
        "key": "nutrition.water", "direction_code": "nutrition", "position": 5,
        "title": "Вода к еде или с собой",
        "task_text": "Вода: стакан воды с основным приёмом пищи или бутылка воды всегда при себе",
        "checklist_template": "Вода к еде или бутылка с собой",
        **DAILY_6,
        "plan_b_text": "Стакан воды с 1 приёмом пищи", "plan_b_target_per_week": None,
        "why_text": "Пищеварение, энергия, меньше жажды, принятой за голод.",
        "materials_text": "Руководство, нед. 4; подкаст, вып. 5: что и сколько пить",
        "prep_step_text": "Найти бутылку для воды и положить её туда, где она будет на виду.",
        "materials": [
            guide("week-4", "неделя 4, вода"),
            podcast(5, "9jb2eaDO3Mg", "что и сколько пить"),
        ],
    },
    {
        "key": "nutrition.meal_prep", "direction_code": "nutrition", "position": 6,
        "title": "Заготовки еды",
        "task_text": "Заготовки: приготовить еду на 3–7 дней вперёд",
        "checklist_template": "Заготовки еды на 3–7 дней",
        **WEEKLY_1_OR_2,
        "plan_b_text": "Заготовка на 2 дня: нарезать овощи, сварить крупу", "plan_b_target_per_week": None,
        "why_text": "Меньше решений в будни, проще держать уровни 1–5.",
        "materials_text": "Руководство: «нарежь один раз»; подкаст, вып. 18; нужны идеи заготовок и рецепты",
        "prep_step_text": "Выбрать день заготовок и блюда на 3–7 дней.",
        "rules": {
            "weekly_hint": "Выбери день, но если получится раньше или в другой день, просто отметь в чек-листе.",
        },
        "materials": [
            guide("cut-once", "«нарежь один раз»"),
            podcast(18, "51bnk2cnThA", "как всё успеть"),
            card("meal-prep-ideas", "Идеи заготовок"),
            card("meal-prep-recipes", "Рецепты заготовок"),
        ],
    },
    {
        "key": "nutrition.food_diary", "direction_code": "nutrition", "position": 7,
        "title": "Пищевой дневник",
        "task_text": "Пищевой дневник: фото каждого приёма пищи прямо в бот или запись в удобном приложении или блокноте",
        "checklist_template": "Пищевой дневник: фото каждого приёма пищи прямо в бот или запись в удобном приложении или блокноте",
        **DAILY_6,
        "plan_b_text": "Записывать только основные приёмы пищи", "plan_b_target_per_week": None,
        "why_text": "Видно, что, когда и сколько ешь и как держатся уровни 1–6. Без калорий и оценок.",
        "materials_text": "Подкаст, вып. 17; нужна карточка",
        "prep_step_text": "Выбрать удобный способ вести дневник.",
        "rules": {"diary_prompt": "Это вся еда за сегодня? Если что-то забылось, запиши хотя бы текстом"},
        "materials": [
            podcast(17, "q_owxn5oOe0", "интуитивное питание и пищевые привычки"),
            card("food-diary", "Как вести пищевой дневник"),
            card("80-20", "Принцип 80/20 в режиме поддержания"),
        ],
    },
    {
        "key": "nutrition.drinks", "direction_code": "nutrition", "position": 8,
        "title": "Напитки без калорий",
        "task_text": "Сладкие и калорийные напитки заменить водой или альтернативой без калорий",
        "checklist_template": "Сладкие и калорийные напитки заменить водой или альтернативой без калорий",
        **DAILY_6,
        "plan_b_text": "Не больше 1 сладкого напитка в день", "plan_b_target_per_week": None,
        "why_text": "Напитки — самый незаметный источник сахара.",
        "materials_text": "Посты про сахар, алкоголь, кофе, энергетики, сахарозаменители; подкаст, вып. 6",
        "prep_step_text": "Выбрать альтернативы привычным сладким напиткам.",
        "rules": {},
        "materials": [
            post(3182, "Добавленный сахар"),
            post(3156, "Алкоголь"),
            post(3140, "Кофе"),
            post(3196, "Энергетики"),
            post(3300, "Сахарозаменители"),
            podcast(6, "MIYX0e4B_fY", "кофе, энергетики, алкоголь"),
            card("alcohol", "Алкоголь"),
            card("caffeine", "Кофеин"),
        ],
    },
    {
        "key": "nutrition.daily_portions", "direction_code": "nutrition", "position": 9,
        "title": "Нормы овощей и белка",
        "task_text": "4+ порции овощей и 3–4 порции белка за день",
        "checklist_template": "4+ порции овощей и 3–4 порции белка за день",
        **DAILY_6,
        "plan_b_text": "3 порции овощей и 3 белка", "plan_b_target_per_week": None,
        "why_text": "Усложнение уровней 1 и 2.",
        "materials_text": "Руководство: не менее 500 г овощей в день; нужна карточка",
        "prep_step_text": "Прикинуть порции на день.",
        "rules": {"replaces_tracks": ["nutrition.vegetables", "nutrition.protein"]},
        "materials": [
            guide("vegetable-norm", "Не менее 500 г овощей в день"),
            card("food-group-portions", "Нормы по группам продуктов"),
        ],
    },
    # sleep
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
        "title": "Без экранов за 60 минут до сна",
        "task_text": "Без экранов за 60 минут до сна",
        "checklist_template": "Прошлой ночью: без экранов за 60 минут до сна",
        **DAILY_5, "report_scope": "night",
        "plan_b_text": "30 минут", "plan_b_target_per_week": None,
        "why_text": "Лента и сообщения перед сном отодвигают отбой и мешают уснуть.",
        "materials_text": "Руководство, мини-челлендж нед. 2; нужна карточка «чем заняться вместо телефона»",
        "prep_step_text": "Выбрать, где телефон будет заряжаться ночью — не у кровати.",
        "required_params": [P_BEDTIME_OPT],
        "rules": {"screen_free_minutes": 60, "plan_b_screen_free_minutes": 30},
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
        "checklist_template": "Дневной свет 10+ минут в первые 2 часа после подъёма",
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
        "title": "Отбой в окне 1 час",
        "task_text": "Прошлой ночью отбой в своём окне 1 час (например, 23:00–0:00)",
        "checklist_template": "Прошлой ночью: отбой в {bedtime} ±30 минут",
        **DAILY_6, "report_scope": "night",
        "plan_b_text": "Окно 2 часа", "plan_b_target_per_week": None,
        "why_text": "Подготовка к постоянному расписанию.",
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
        "key": "sleep.duration_8h", "direction_code": "sleep", "position": 7,
        "title": "Сон 8+ часов",
        "task_text": "Прошлой ночью сон 8+ часов",
        "checklist_template": "Прошлой ночью сон 8+ часов",
        **DAILY_5, "report_scope": "night",
        "plan_b_text": "7,5+ часа", "plan_b_target_per_week": None,
        "why_text": "Большинству взрослых нужно 7–9 часов сна. 8 часов дают запас на восстановление.",
        "materials_text": "Подкаст, вып. 11",
        "prep_step_text": "Запланировать время для 8 часов сна.",
        "required_params": [P_WAKE_TIME_OPT],
        "rules": {"sleep_hours": 8, "plan_b_sleep_hours": 7.5},
        "materials": [
            podcast(11, "3Kxj6vn507U", "зачем спим, сколько надо, какие мы птицы"),
        ],
    },
    {
        "key": "sleep.consistent_schedule", "direction_code": "sleep", "position": 8,
        "title": "Постоянное расписание",
        "task_text": "Отбой и подъём каждый день в своё время ±30 минут",
        "checklist_template": "Прошлой ночью отбой в {bedtime} ±30 минут, сегодня подъём в окне {wake_window}",
        "cadence": "daily", "target_per_week": 7, "target_choices": None, "min_start_per_week": 5, "day_mode": "any", "report_scope": "night",
        "plan_b_text": "6 из 7", "plan_b_target_per_week": 6,
        "why_text": "Финал направления: ровный режим без «отсыпания» на выходных.",
        "materials_text": "Руководство, нед. 3–4; нужна карточка",
        "prep_step_text": "Выбрать постоянное время отбоя и подъёма.",
        "rules": {"wake_window_minutes": 60, "bedtime_tolerance_minutes": 30, "replaces_tracks": ["wake", "sleep.consistent_bedtime"]},
        "required_params": [P_WAKE_WINDOW, P_BEDTIME],
        "materials": [
            guide("week-3-sleep", "неделя 3, режим сна"),
            guide("week-4-sleep", "неделя 4, отбой"),
            card("consistent-schedule", "Постоянное расписание сна"),
        ],
    },
    # activity
    {
        "key": "activity.walk_20", "direction_code": "activity", "position": 1,
        "title": "Прогулка 20 минут",
        "task_text": "Прогулка 20 минут или 2 000 шагов",
        "checklist_template": "Прогулка 20 минут или 2 000 шагов",
        **DAILY_6,
        "plan_b_text": "10 минут или 1 000 шагов", "plan_b_target_per_week": None,
        "why_text": "Повседневное движение влияет на расход энергии сильнее, чем тренировки, и улучшает настроение.",
        "materials_text": "Руководство, нед. 1; пост: из чего складывается расход энергии; подкаст, вып. 24: активность и ментальное здоровье",
        "prep_step_text": "Выбрать маршрут прогулки.",
        "rules": {**WALK_RULES, "walk_minutes": 20, "steps_alternative": 2000, "plan_b_walk_minutes": 10, "plan_b_steps_alternative": 1000},
        "materials": [
            guide("week-1-activity", "неделя 1, прогулки"),
            post(3040, "Из чего складывается расход энергии"),
            podcast(24, "9su8CiQIwFI", "физическая активность и ментальное здоровье"),
        ],
    },
    {
        "key": "activity.strength_mini", "direction_code": "activity", "position": 2,
        "title": "Силовая мини-тренировка",
        "task_text": "Силовая мини-тренировка 15–20 минут",
        "checklist_template": "Силовая мини-тренировка 15–20 минут",
        "cadence": "weekly", "target_per_week": 1, "target_choices": None, "min_start_per_week": None, "day_mode": "pick_days",
        "plan_b_text": "10 минут", "plan_b_target_per_week": None,
        "why_text": "После 30 лет теряется 0,8–1% мышц в год. Мышцы держат силу, кости и самостоятельность в старости.",
        "materials_text": "Руководство: мышцы и долголетие; подкаст, вып. 16: тренировки и жизнь; пост про крепатуру; нужны 2–3 видеокомплекса",
        "prep_step_text": "Выбрать день и место для тренировки.",
        "rules": {"workout_kind": "strength", "trend_strength_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING,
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
        "key": "activity.walk_30", "direction_code": "activity", "position": 3,
        "title": "Прогулка 30 минут",
        "task_text": "Прогулка 30 минут или 3 000 шагов",
        "checklist_template": "Прогулка 30 минут или 3 000 шагов",
        **DAILY_6,
        "plan_b_text": "20 минут или 2 000 шагов", "plan_b_target_per_week": None,
        "why_text": "Совет: часть прогулки после еды. 15 минут ходьбы после еды снижают сахар в крови на 22%.",
        "materials_text": "Руководство, нед. 2 (PMID 30387144); подкаст, вып. 3",
        "prep_step_text": "Выбрать приём пищи, после которого удобно пройтись 15 минут.",
        "rules": {**WALK_RULES, "walk_minutes": 30, "steps_alternative": 3000, "plan_b_walk_minutes": 20, "plan_b_steps_alternative": 2000},
        "materials": [
            guide("week-2-activity", "неделя 2, прогулка после еды"),
            research("pmid-30387144", "Ходьба после еды и сахар в крови (PMID 30387144)", "https://pubmed.ncbi.nlm.nih.gov/30387144/"),
            podcast(3, "aEkzZvVy9nM", "активность, вред ограничений, простой подход к питанию"),
        ],
    },
    {
        "key": "activity.walk_45", "direction_code": "activity", "position": 4,
        "title": "Прогулка 45 минут",
        "task_text": "Прогулка 45 минут или 4 500 шагов",
        "checklist_template": "Прогулка 45 минут или 4 500 шагов",
        **DAILY_6,
        "plan_b_text": "30 минут или 3 000 шагов", "plan_b_target_per_week": None,
        "why_text": "45 минут в день закрывают рекомендацию ВОЗ: 150–300 минут умеренной активности в неделю.",
        "materials_text": "Руководство, нед. 3; подкаст, вып. 14: фитнес-гаджеты",
        "prep_step_text": "Найти новый маршрут на 45 минут.",
        "rules": {**WALK_RULES, "walk_minutes": 45, "steps_alternative": 4500, "plan_b_walk_minutes": 30, "plan_b_steps_alternative": 3000},
        "materials": [
            guide("week-3-activity", "неделя 3, прогулки"),
            podcast(14, "hYUb5u4q7o8", "фитнес-гаджеты: помогают или мешают"),
        ],
    },
    {
        "key": "activity.additional_training", "direction_code": "activity", "position": 5,
        "title": "Дополнительные тренировки",
        "task_text": "Дополнительная тренировка: бассейн, велосипед или другое кардио, танцы, игровые виды спорта",
        "checklist_template": "Дополнительная тренировка: бассейн, велосипед или другое кардио, танцы, игровые виды спорта",
        "cadence": "weekly", "target_per_week": 2, "target_choices": None, "min_start_per_week": 1, "day_mode": "pick_days",
        "plan_b_text": "1 раз в неделю", "plan_b_target_per_week": 1,
        "why_text": "Выносливость и сердце. Новый вид движения держит интерес.",
        "materials_text": "Руководство, мини-челлендж нед. 3; подкаст, вып. 39; пост про растяжку",
        "prep_step_text": "Выбрать занятие и дни.",
        "rules": {"workout_kind": "other", "trend_other_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING},
        "materials": [
            guide("challenge-week-3", "мини-челлендж недели 3"),
            podcast(39, "G7lUmBwgU1o", "мифы о тренировках"),
            post(3288, "Растяжка"),
        ],
    },
    {
        "key": "activity.strength_twice", "direction_code": "activity", "position": 6,
        "title": "Силовые 2 раза в неделю",
        "task_text": "Силовая тренировка 2 раза в неделю",
        "checklist_template": "Силовая тренировка",
        "cadence": "weekly", "target_per_week": 2, "target_choices": None, "min_start_per_week": 1, "day_mode": "pick_days",
        "plan_b_text": "1 раз в неделю", "plan_b_target_per_week": 1,
        "why_text": "Силовые 2 раза в неделю — рекомендация ВОЗ.",
        "materials_text": "Подкаст, вып. 27; видеокомплексы из уровня 2",
        "prep_step_text": "Выбрать два дня для силовых тренировок.",
        "rules": {"workout_kind": "strength", "trend_strength_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING,
                  "weekly_hint": "Выбери дни, но если получится раньше или в другой день, просто отметь в чек-листе."},
        "materials": [
            podcast(27, "sO5gOhhq9lc", "врач Григорий Жежа о том, что укреплять"),
            video("strength-home", "2–3 силовых комплекса по 15–20 минут без инвентаря"),
        ],
    },
    {
        "key": "activity.walk_60", "direction_code": "activity", "position": 7,
        "title": "Прогулка 60 минут",
        "task_text": "Прогулка 60 минут или 6 000 шагов",
        "checklist_template": "Прогулка 60 минут или 6 000 шагов",
        **DAILY_6,
        "plan_b_text": "45 минут или 4 500 шагов", "plan_b_target_per_week": None,
        "why_text": "Движение становится частью дня.",
        "materials_text": "Руководство, нед. 4",
        "prep_step_text": "Решить, какую часть прогулки можно встроить в дорогу.",
        "rules": {**WALK_RULES, "walk_minutes": 60, "steps_alternative": 6000, "plan_b_walk_minutes": 45, "plan_b_steps_alternative": 4500},
        "materials": [
            guide("week-4-activity", "неделя 4, активность"),
            podcast(14, "hYUb5u4q7o8", "фитнес-гаджеты: помогают или мешают"),
        ],
    },
    {
        "key": "activity.walk_75", "direction_code": "activity", "position": 8,
        "title": "Прогулка 75 минут",
        "task_text": "Прогулка 75 минут или 7 500 шагов",
        "checklist_template": "Прогулка 75 минут или 7 500 шагов",
        **DAILY_6,
        "plan_b_text": "60 минут или 6 000 шагов", "plan_b_target_per_week": None,
        "why_text": "Цель направления: больше 7 000 шагов в день без учёта тренировок.",
        "materials_text": "Руководство, нед. 4",
        "prep_step_text": "Решить, какую часть прогулки можно встроить в дорогу.",
        "rules": {**WALK_RULES, "walk_minutes": 75, "steps_alternative": 7500, "plan_b_walk_minutes": 60, "plan_b_steps_alternative": 6000},
        "materials": [
            guide("week-4-activity", "неделя 4, активность"),
            podcast(14, "hYUb5u4q7o8", "фитнес-гаджеты: помогают или мешают"),
        ],
    },
    {
        "key": "activity.combined_training", "direction_code": "activity", "position": 9,
        "title": "2 силовые и 2–3 дополнительные",
        "task_text": "Тренировки: 2 силовые и 2–3 дополнительные в неделю",
        "checklist_template": "Тренировки: 2 силовые и 2–3 дополнительные в неделю",
        "cadence": "weekly", "target_per_week": 4, "target_choices": [4, 5], "min_start_per_week": 3, "day_mode": "pick_days",
        "plan_b_text": "2 силовые и 1 дополнительная", "plan_b_target_per_week": 3,
        "why_text": "Полный набор: сила, выносливость и разнообразие.",
        "materials_text": "Видеокомплексы из уровня 2; материалы уровня 5",
        "prep_step_text": "Запланировать силовые и дополнительные тренировки.",
        "rules": {"composition": [{"kind": "strength", "count": 2, "label": "Силовая"}, {"kind": "other", "count": 2, "label": "Дополнительная"}], "trend_strength_counts": True, "trend_other_counts": True, "trend_note": TREND_NOTE, "medical_warning": MEDICAL_WARNING, "replaces_tracks": ["strength", "other"]},
        "materials": [
            video("strength-home", "2–3 силовых комплекса по 15–20 минут без инвентаря"),
            guide("challenge-week-3", "мини-челлендж недели 3"),
            podcast(39, "G7lUmBwgU1o", "мифы о тренировках"),
            post(3288, "Растяжка"),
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
    "sleep.duration_7h": "sleep.duration_7h", "sleep.duration_8h": "sleep.duration_7h",
    "sleep.no_screens_30": "evening_screens",
    "sleep.consistent_bedtime": "sleep.consistent_bedtime",
    "activity.walk_20": "walk", "activity.walk_30": "walk", "activity.walk_45": "walk",
    "activity.walk_60": "walk", "activity.walk_75": "walk",
    "activity.strength_mini": "strength", "activity.strength_twice": "strength",
    "activity.additional_training": "other",
}
MAIN_LEVEL_COUNTS = {"nutrition": 7, "sleep": 6, "activity": 6}
DIFFICULTY_BY_POSITION = (1, 1, 2, 2, 3, 3, 4, 5, 5)
for _level in LEVELS:
    _level["difficulty"] = DIFFICULTY_BY_POSITION[_level["position"] - 1]
    _level["tier"] = "main" if _level["position"] <= MAIN_LEVEL_COUNTS[_level["direction_code"]] else "advanced"
    _level["rules"] = {**(_level.get("rules") or {}), "track": LEVEL_TRACKS.get(_level["key"], _level["key"])}
    if _level["direction_code"] == "nutrition":
        _level["materials"].append(card("food-ideas", "Подсказки и рецепты к заданию"))

# Стабильные ключи старых челленджей сохраняются по смыслу.
MINI_CHALLENGES: list[dict[str, Any]] = [
    {"key": key, "position": pos, "text": text}
    for pos, (key, text) in enumerate([
        ("challenge.01", "Спланировать и купить овощи на неделю"),
        ("challenge.vegetable_variety", "Есть овощи разных цветов и бобовые хотя бы 2 раза за неделю"),
        ("challenge.protein_shopping", "Спланировать и купить белок на неделю"),
        ("challenge.dairy", "1 порция молочных продуктов в день"),
        ("challenge.fat_shopping", "Спланировать и купить источники полезных жиров"),
        ("challenge.red_fish", "1–2 порции красной рыбы за неделю"),
        ("challenge.plate_recipe", "Приготовить новое блюдо по методу тарелки"),
        ("challenge.03", "Попробовать новый вид активности: бассейн, велосипед, танцы, игру"),
        ("challenge.flavored_water", "Попробовать воду с лимоном, огурцом или мятой"),
        ("challenge.caffeine", "Кофеин не позже 14:00 (или за 8 часов до сна) хотя бы 5 дней"),
        ("challenge.prep_recipe", "Сделать заготовку по новому рецепту"),
        ("challenge.sitting_breaks", "Перерывы в сидении: каждый час сидения — 2–3 минуты движения, хотя бы 3 рабочих дня"),
        ("challenge.hunger_scale", "Шкала голода и сытости: перед едой и в конце оценить голод от 1 до 10"),
        ("challenge.11", "Подниматься по лестнице вместо лифта"),
        ("challenge.active_weekend", "Активный выходной: 60+ минут движения на природе или в спорте"),
        ("challenge.evening_ritual", "Вечерний ритуал 3 вечера: приглушить свет, проветрить спальню, спокойное занятие без экрана"),
        ("challenge.10", "10 000 шагов хотя бы за один день"),
        ("challenge.bedroom", "Подготовить спальню: затемнить, убрать телефон из кровати, проверить температуру"),
        ("challenge.07", "Лечь на 30 минут раньше обычного 2 вечера подряд"),
        ("challenge.04", "Съесть 15+ разных продуктов за один день"),
        ("challenge.08", "Попробовать новый источник белка из списка продуктов"),
        ("challenge.09", "Прожить день без сладких напитков"),
        ("challenge.14", "Приготовить завтрак с двумя источниками белка"),
        ("challenge.13", "3 раза за неделю поужинать за 3 часа до сна"),
        ("challenge.12", "Перечитать и обновить свои цели"),
        ("challenge.16", "Написать себе, что изменилось с начала программы"),
    ], start=1)
]

NUTRITION_CHALLENGES = {
    "nutrition.vegetables": ("challenge.01", "challenge.vegetable_variety"),
    "nutrition.protein": ("challenge.protein_shopping", "challenge.dairy"),
    "nutrition.fats": ("challenge.fat_shopping", "challenge.red_fish"),
    "nutrition.plate": ("challenge.plate_recipe",),
    "nutrition.water": ("challenge.flavored_water",),
    "nutrition.meal_prep": ("challenge.prep_recipe",),
    "nutrition.food_diary": ("challenge.hunger_scale",),
}
