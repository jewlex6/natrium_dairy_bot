"""Черновые тексты бота из brief.md («Путь человека», «Текст „Как работает бот“»).

Тело — HTML-разметка Telegram. Плейсхолдеры {name} подставляет services/texts.py с экранированием.
Тон: на «ты», без родовых окончаний.
"""

from natrium.seed.app_texts import APP_TEXTS

BOT_TEXTS: list[dict[str, str]] = [
    {
        "key": "access.none",
        "description": "Человек ещё не ученик",
        "body": (
            "🔒 Доступ к программе пока не открыт.\n"
            "Чтобы получить доступ, напиши {contact}. Когда доступ откроют, бот пришлёт сообщение сюда."
        ),
    },
    {"key": "access.active", "description": "Доступ открыт бессрочно", "body": "✅ Доступ открыт."},
    {"key": "access.until", "description": "Доступ открыт до даты", "body": "✅ Доступ открыт до {ends_on}."},
    {
        "key": "access.expired",
        "description": "Доступ закончился или убран (ответ и сообщение бота)",
        "body": (
            "⏸ Доступ на паузе. Прогресс сохранён, продолжим с того же места.\n"
            "Чтобы вернуться, напиши {contact}."
        ),
    },
    {
        "key": "access.granted",
        "description": "Сообщение: доступ открыт",
        "body": "✅ Доступ открыт. Задания и настройки — в приложении «Натриум», чек-листы будут приходить сюда, в чат.",
    },
    {
        "key": "access.returned",
        "description": "Сообщение: доступ вернули",
        "body": "✅ Доступ открыт. Прогресс сохранён — программа продолжится с того же места.",
    },
    {"key": "access.term_line", "description": "Сообщение об открытии: строка о сроке", "body": "Доступ до {ends_on}"},
    {
        "key": "checklist.title.morning",
        "description": "Заголовок утреннего чек-листа",
        "body": "<b>Чек-лист за вчера · {date}</b>",
    },
    {
        "key": "checklist.title.evening",
        "description": "Заголовок вечернего чек-листа",
        "body": "<b>Чек-лист за сегодня · {date}</b>",
    },
    {
        "key": "checklist.closed",
        "description": "Срок отметки прошёл",
        "body": "⏱ Срок отметки прошёл",
    },
    {
        "key": "checklist.excused",
        "description": "Закрытый чек-лист: день не учтён из-за сбоя",
        "body": "Из-за сбоя бота этот день не засчитан как пропуск.",
    },
    {
        "key": "checklist.summary",
        "description": "Итог дня",
        "body": "<b>Итог дня · {date}</b>: сделано {done} из {total}\n\n{progress}",
    },
    {
        "key": "checklist.reminder",
        "description": "Напоминание о чек-листе",
        "body": "Чек-лист за {date} ещё ждёт отметок. Это минута, а серия держится на отметках, даже «не сегодня» считается.",
    },
    {
        "key": "checklist.none_open",
        "description": "Открытых чек-листов нет",
        "body": "Открытых чек-листов сейчас нет. Следующий придёт {when} — за {report}.",
    },
    {
        "key": "checklist.cb_expired",
        "description": "Всплывающее: отмечать уже поздно",
        "body": "Срок отметки уже прошёл",
    },
    {
        "key": "checklist.cb_already",
        "description": "Всплывающее: уже отмечено",
        "body": "Уже отмечено",
    },
    {
        "key": "checklist.cb_goal_met",
        "description": "Всплывающее: цель недели уже выполнена",
        "body": "Цель недели уже выполнена",
    },
    {
        "key": "checklist.nothing_left",
        "description": "Чек-лист, где не осталось заданий",
        "body": "Отмечать нечего: цель недели выполнена.",
    },
    {
        "key": "bot.fallback",
        "description": "Ответ на сообщение, которое бот не разбирает",
        "body": "Тут я понимаю кнопки, команды и фото еды. Остальное — в приложении «Натриум».",
    },

    # --- этап 03: прогрессия ---------------------------------------------------------------------
    {
        "key": "progress.week.title",
        "description": "Заголовок итогов недели",
        "body": "📊 <b>Итоги недели {week}</b>\nЗаполнено дней: {completed} из {days}.",
    },
    {
        "key": "progress.week.line",
        "description": "Строка направления в итогах недели",
        "body": "{emoji} {title}: <b>{done} из {per_week}</b> {mark}{note}",
    },
    {
        "key": "progress.week.note.plan_b",
        "description": "Пометка: идёт План Б",
        "body": "План Б",
    },
    {
        "key": "progress.week.note.holding",
        "description": "Пометка: задание закреплено, ждёт новое",
        "body": "закреплено, ждёт нового задания",
    },
    {
        "key": "progress.week.note.prev",
        "description": "Пометка: сравнение с прошлой неделей",
        "body": "на прошлой неделе: {prev}",
    },
    {
        "key": "progress.week.note.excused",
        "description": "Итог недели: пометка направления, если неделя не оценивается",
        "body": "не оценивается",
    },
    {
        "key": "progress.week.excused",
        "description": "Итог недели: сколько дней не учтено из-за сбоя",
        "body": "Из-за сбоя не учтено дней: {n}. Цель недели не больше числа учтённых дней.",
    },
    {
        "key": "progress.week.no_directions",
        "description": "Нет заданий в чек-листе",
        "body": "На этой неделе заданий в чек-листе не было.",
    },
    {
        "key": "progress.week.changes_head",
        "description": "Заголовок «Что меняется»",
        "body": "<b>Что дальше</b>",
    },
    {
        "key": "progress.week.change.new_level",
        "description": "Открылся новый уровень",
        "body": "{emoji} Закреплено: «{old}». Новое задание: «{new}». Настрой его кнопкой в сообщении ниже, и оно появится в чек-листе со следующей недели.",
    },
    {
        "key": "progress.week.change.setup_pending",
        "description": "Новое задание ждёт настройки",
        "body": "{emoji} Новое задание «{new}» ждёт настройки. Пока в чек-листе прежнее.",
    },
    {
        "key": "progress.week.change.maintenance",
        "description": "Направление пройдено",
        "body": "{emoji} Направление пройдено! «{old}» ещё побудет в чек-листе, а потом станет привычкой — раз в неделю бот будет спрашивать, держится ли она.",
    },
    {
        "key": "progress.week.change.reconsolidated",
        "description": "Привычка снова закреплена",
        "body": "{emoji} Привычка «{old}» снова закреплена. Прежнее задание вернётся со следующей недели.",
    },
    {
        "key": "progress.week.change.raise_frequency",
        "description": "Можно поднять частоту",
        "body": "{emoji} Можно поднять частоту — вопрос в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.low_performance",
        "description": "Две недели ниже половины цели",
        "body": "{emoji} Две недели подряд было непросто, и это нормально. Варианты облегчить задание — в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.accelerated_failed",
        "description": "Ускорение не сработало",
        "body": "{emoji} Ускоренный путь не получился — идём обычным. Варианты — в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.plan_b_return",
        "description": "План Б держится",
        "body": "{emoji} План Б получается две недели подряд. Можно вернуться к основному заданию — вопрос в отдельном сообщении.",
    },
    {
        "key": "progress.week.habits",
        "description": "Напоминание проверить привычки",
        "body": "🔁 Закреплённые привычки: отметь в сообщении ниже, держатся ли они.",
    },
    {
        "key": "progress.week.stage",
        "description": "Итог этапа внутри итогов недели",
        "body": "🏁 <b>Итоги этапа {stage}: «{name}»</b>\nНедель: {weeks}, заполнено дней: {completed} из {days}.",
    },
    {
        "key": "progress.stage.line",
        "description": "Выполнения по направлению за этап",
        "body": "{emoji} {title}: {done} выполнений за этап",
    },
    {
        "key": "progress.stage.checkpoints",
        "description": "Закреплённые за этап задания",
        "body": "✅ Закреплено на этапе: {list}.",
    },
    {
        "key": "progress.stage.no_checkpoints",
        "description": "Чек-поинтов за этап не было",
        "body": "Чек-поинтов на этом этапе не было — это нормально, у каждого свой темп.",
    },
    {
        "key": "progress.stage.levels",
        "description": "Текущий уровень направления",
        "body": "{emoji} {title}: сейчас уровень {position}",
    },
    {
        "key": "progress.stage.goals",
        "description": "Твоя цель в итоге этапа",
        "body": "🎯 Твоя цель: {goal}",
    },
    {
        "key": "progress.offer.raise_frequency",
        "description": "Предложение поднять частоту",
        "body": "{head}\n\nДве недели подряд получается {freq}. Можно сделать шаг к цели уровня ({target}). Какую частоту берём со следующей недели?",
    },
    {
        "key": "progress.offer.low_performance",
        "description": "Предложение при двух слабых неделях",
        "body": "{head}\n\nДве недели подряд меньше половины от {freq}. Так бывает, без упрёков. Как поступим?\n\nПлан Б — облегчённая версия: {plan_b}.",
    },
    {
        "key": "progress.offer.accelerated_failed",
        "description": "Предложение после неудачного ускорения",
        "body": "{head}\n\nУскоренная неделя не получилась, возвращаемся к обычным правилам. Остаёмся на цели ({target}) или берём частоту пониже?",
    },
    {
        "key": "progress.offer.plan_b_return",
        "description": "Предложение вернуться с Плана Б",
        "body": "{head}\n\nПлан Б получается две недели подряд. Возвращаемся к основному заданию ({freq}) или остаёмся на облегчённом?",
    },
    {
        "key": "progress.offer.habit_slipping",
        "description": "Привычка не держится",
        "body": "{head}\n\nПривычка две недели подряд не держится. Это поправимо. Можно посмотреть советы или вернуть задание в чек-лист — текущее задание направления подождёт, а его прогресс сохранится.",
    },
    {"key": "progress.opt.keep", "description": "Кнопка «Оставить цель»", "body": "Оставить цель"},
    {"key": "progress.opt.stay", "description": "Кнопка «Оставить как есть»", "body": "Оставить как есть"},
    {"key": "progress.opt.plan_b", "description": "Кнопка «Взять План Б»", "body": "Взять План Б"},
    {"key": "progress.opt.main", "description": "Кнопка «Вернуться к основному»", "body": "Вернуться к основному"},
    {"key": "progress.opt.tips", "description": "Кнопка «Советы»", "body": "Советы"},
    {"key": "progress.opt.return", "description": "Кнопка «Вернуть привычку»", "body": "Вернуть привычку"},
    {"key": "progress.when.now", "description": "Приписка: действует уже сейчас", "body": "уже на этой неделе"},
    {"key": "progress.when.next_week", "description": "Приписка: действует со следующей недели", "body": "со следующей недели"},
    {
        "key": "progress.settled.f",
        "description": "Ответ: частота выбрана",
        "body": "✅ Частота: {freq}, {when}.",
    },
    {
        "key": "progress.settled.keep",
        "description": "Ответ: цель оставлена",
        "body": "✅ Остаёмся на цели уровня. Продолжаем.",
    },
    {
        "key": "progress.settled.stay",
        "description": "Ответ: всё оставлено как есть",
        "body": "✅ Оставляем как есть. Продолжаем.",
    },
    {
        "key": "progress.settled.plan_b",
        "description": "Ответ: взят План Б",
        "body": "✅ План Б: {plan_b}. Действует {when}. Вернуться к основному можно, когда станет проще.",
    },
    {
        "key": "progress.settled.main",
        "description": "Ответ: основное задание вернулось",
        "body": "✅ Возвращаемся к основному заданию {when}.",
    },
    {
        "key": "progress.settled.return",
        "description": "Ответ: привычка вернулась в чек-лист",
        "body": "✅ Привычка вернётся в чек-лист {when}. Текущее задание направления подождёт, его прогресс сохранится.",
    },
    {
        "key": "progress.settled.return_denied",
        "description": "Ответ: вернуть привычку пока нельзя",
        "body": "Сейчас вернуть привычку не получится: в этом направлении уже есть задание, которое ждёт настройки или возврата. Попробуй после настройки.",
    },
    {
        "key": "progress.tips",
        "description": "Советы по привычке",
        "body": "{head}\n\n<b>Зачем это нужно</b>\n{why}\n\n<b>Материалы</b>\n{materials}",
    },
    {
        "key": "progress.tips.no_materials",
        "description": "Советы: материалов пока нет",
        "body": "• Материалы для этого задания ещё не готовы.",
    },
    {
        "key": "progress.checkpoint",
        "description": "Сообщение о чек-поинте",
        "body": "🎉 <b>Чек-поинт!</b> {emoji} {direction}: задание «{old}» закреплено.{goal_line}\n\nНовое задание: <b>{new}</b>\n{task}\n\nНастрой его — оно появится в чек-листе со следующей недели.",
    },
    {
        "key": "progress.checkpoint_goal",
        "description": "Твоя цель в чек-поинте",
        "body": "\n🎯 Твоя цель: {goal}",
    },
    {
        "key": "progress.direction_done",
        "description": "Направление пройдено полностью",
        "body": "🏆 <b>Направление «{direction}» пройдено!</b> {emoji} Задание «{old}» закреплено.{goal_line}\n\nДальше направление переходит в режим поддержания: раз в неделю бот спрашивает, держится ли привычка.",
    },
    {
        "key": "progress.program_done",
        "description": "Все направления пройдены",
        "body": "🌟 Все три направления пройдены! Остаются проверки привычек.",
    },
    {
        "key": "progress.btn.setup",
        "description": "Кнопка «Настроить задание»",
        "body": "Настроить новое задание",
    },
    {
        "key": "progress.habits.head",
        "description": "Заголовок проверки привычек",
        "body": "🔁 <b>Закреплённые привычки</b>\nДержится ли это сейчас?",
    },
    {
        "key": "progress.habits.item",
        "description": "Строка проверки привычек",
        "body": "{n}. {emoji} {title}",
    },
    {"key": "progress.habits.yes", "description": "Ответ о привычке: да", "body": "— держится ✅"},
    {"key": "progress.habits.sometimes", "description": "Ответ о привычке: иногда", "body": "— иногда 🔸"},
    {"key": "progress.habits.no", "description": "Ответ о привычке: нет", "body": "— не держится ➖"},
    {"key": "progress.btn.habit_y", "description": "Кнопка привычки: держится", "body": "{n} · Да"},
    {"key": "progress.btn.habit_s", "description": "Кнопка привычки: иногда", "body": "{n} · Иногда"},
    {"key": "progress.btn.habit_n", "description": "Кнопка привычки: нет", "body": "{n} · Нет"},
    {
        "key": "progress.cb_expired",
        "description": "Всплывающее: предложение устарело",
        "body": "Это предложение уже неактуально.",
    },
    {
        "key": "progress.cb_already",
        "description": "Всплывающее: ответ уже сохранён",
        "body": "Ответ уже сохранён.",
    },
    # --- мини-челленджи -----------------------------------------------------------------------------------------
    {
        "key": "challenges.title",
        "description": "Мини-челленджи: заголовок сообщения",
        "body": "🎯 <b>Мини-челленджи недели {week}</b>",
    },
    {
        "key": "challenges.row_points",
        "description": "Мини-челленджи: направление с невыполненным челленджем",
        "body": "{emoji} {title} · +{points} очков",
    },
    {
        "key": "challenges.row_done",
        "description": "Мини-челленджи: направление с выполненным челленджем",
        "body": "{emoji} {title} · ✅ выполнено",
    },
    {
        "key": "challenges.row_none",
        "description": "Мини-челленджи: направление без челленджа",
        "body": "{emoji} {title}\nНа этой неделе нет челленджа",
    },
    {
        "key": "challenges.btn.mark",
        "description": "Кнопка отметки мини-челленджа в чате",
        "body": "Отметить: {emoji} {title}",
    },
    {
        "key": "challenges.count",
        "description": "Строка счёта мини-челленджей в чек-листе и итогах недели",
        "body": "🎯 Мини-челленджи недели: выполнено {done} из {total}",
    },
    {
        "key": "challenges.btn.open",
        "description": "Кнопка открытия списка мини-челленджей",
        "body": "🎯 Мини-челленджи",
    },
    {
        "key": "challenges.not_started",
        "description": "Мини-челленджи: недель ещё нет",
        "body": "Челленджи появятся вместе с первым чек-листом.",
    },
    {
        "key": "progress.cb_challenge_done",
        "description": "Всплывающее: челлендж отмечен",
        "body": "Челлендж отмечен! 🎯",
    },
    {
        "key": "progress.cb_challenge_unavailable",
        "description": "Всплывающее: челлендж уже неактуален",
        "body": "Этот челлендж уже неактуален.",
    },
    {
        "key": "progress.cb_challenge_already",
        "description": "Всплывающее: челлендж уже был отмечен",
        "body": "Уже отмечено.",
    },
    {
        "key": "progress.pending_setup",
        "description": "Напоминание настроить новое задание",
        "body": "{emoji} Новое задание «{title}» ждёт настройки.",
    },
]

HOW_IT_WORKS_SCREENS = 6


# --- этап 04: награды, контент, итог этапа и опрос -------------------------------------------------------------

STATUS_TITLES = {
    "start": "Старт", "rhythm": "В ритме", "confident": "Уверенный шаг", "lifestyle": "Образ жизни",
    "legend": "Легенда Натриума",
}

# (ключ, значок, название, условие) — brief, «Достижения»; порядок задаёт services/rewards_rules.ACHIEVEMENTS
ACHIEVEMENT_TEXTS: list[tuple[str, str, str]] = [
    ("first_step", "Первый шаг", "Первый отмеченный чек-лист"),
    ("streak_7", "Неделя в ритме", "Серия 7 дней"),
    ("streak_30", "Месяц в ритме", "Серия 30 дней"),
    ("streak_100", "Сотня", "Серия 100 дней"),
    ("perfect_week", "Идеальная неделя", "Все цели недели по трём направлениям"),
    ("first_checkpoint_nutrition", "Первый чек-поинт: питание", "Пройден первый уровень питания"),
    ("first_checkpoint_sleep", "Первый чек-поинт: сон", "Пройден первый уровень сна"),
    ("first_checkpoint_activity", "Первый чек-поинт: активность", "Пройден первый уровень активности"),
    ("mastery_nutrition", "Мастерство: питание", "Пройдены 7 основных уровней питания"),
    ("mastery_sleep", "Мастерство: сон", "Пройдены 6 основных уровней сна"),
    ("mastery_activity", "Мастерство: активность", "Пройдены 6 основных уровней активности"),
    ("stage_1", "Этап 1", "Завершён 4-недельный этап 1"),
    ("stage_2", "Этап 2", "Завершён 4-недельный этап 2"),
    ("stage_3", "Этап 3", "Завершён 4-недельный этап 3"),
    ("stage_4", "Этап 4", "Завершён 4-недельный этап 4"),
    ("stage_5", "Этап 5", "Завершён 2-недельный этап 5"),
    ("explorer", "Исследователь", "Выполнено 4 мини-челленджа"),
    ("comeback", "Снова в игре", "После перерыва: 3 дня отметок подряд"),
    ("honest", "Честный отчёт", "30 дней без неотмеченных дней, даже с «не сегодня»"),
]

REWARDS_TEXTS: list[dict[str, str]] = [
    {
        "key": "rewards.summary.points",
        "description": "Очки в итоге дня",
        "body": "⭐ +{points} за день · всего {total} · {status}",
    },
    {
        "key": "rewards.summary.streak",
        "description": "Серия в итоге дня",
        "body": "🔥 {streak} {days} · лучшая {best} · ❄️ {freezes}",
    },
    {
        "key": "rewards.summary.checkpoint",
        "description": "До чек-поинта в итоге дня",
        "body": "До чек-поинта: {list}",
    },
    {
        "key": "rewards.cp.weeks",
        "description": "До чек-поинта: сколько недель",
        "body": "{emoji} {weeks} {unit}",
    },
    {
        "key": "rewards.cp.raise",
        "description": "До чек-поинта: подними частоту",
        "body": "{emoji} сначала частота до {target} в неделю",
    },
    {
        "key": "rewards.cp.plan_b",
        "description": "До чек-поинта: идёт План Б",
        "body": "{emoji} после Плана Б",
    },
    {
        "key": "rewards.achievement",
        "description": "Новое достижение",
        "body": "{icon} <b>Новое достижение: {title}</b>\n{condition}",
    },
    {
        "key": "rewards.milestone",
        "description": "Веха серии",
        "body": "🎉 <b>{n} {days} подряд!</b>\nСерия растёт: каждый отмеченный день на счету.{achievement}",
    },
    {
        "key": "rewards.freeze_used",
        "description": "Заморозка спасла серию",
        "body": "❄️ Вчера серию спасла заморозка, осталась {left}.",
    },
    {
        "key": "rewards.freeze_used_last",
        "description": "Последняя заморозка спасла серию",
        "body": "❄️ Вчера серию спасла заморозка. Запас закончился, новая придёт за идеальную неделю.",
    },
    {
        "key": "rewards.excused.one",
        "description": "Один день не засчитан из-за сбоя",
        "body": "Из-за сбоя бота день {date} не засчитан как пропуск.",
    },
    {
        "key": "rewards.excused.many",
        "description": "Несколько дней не засчитаны из-за сбоя",
        "body": "Из-за сбоя бота дни {list} не засчитаны как пропуск.",
    },
    {
        "key": "rewards.excused.keep",
        "description": "Добавка к сообщению о сбое, если у ученика есть серия",
        "body": "Серия и заморозки на месте.",
    },
    {
        "key": "rewards.status_reached",
        "description": "Новый статус",
        "body": "🎉 <b>Новый статус: {status}</b>\nНабрано {points} очков. Продолжай в том же ритме.",
    },
    {
        "key": "rewards.week.points",
        "description": "Очки за неделю",
        "body": "⭐ +{points} за неделю · всего {total} · {status}",
    },
    {
        "key": "rewards.week.streak",
        "description": "Серия в итогах недели",
        "body": "🔥 {streak} {days} · лучшая {best} · ❄️ {freezes}",
    },
    {
        "key": "rewards.week.freeze",
        "description": "Заморозка за идеальную неделю",
        "body": "❄️ За идеальную неделю — новая заморозка. Запас: {freezes}.",
    },
    {
        "key": "rewards.week.freeze_capped",
        "description": "Идеальная неделя, запас заморозок полон",
        "body": "❄️ Идеальная неделя! Запас заморозок уже полный: {freezes}.",
    },
    {
        "key": "stage.caption",
        "description": "Подпись к картинке этапа",
        "body": "<b>Итоги этапа {stage}: {name}</b>\nДней заполнено: {done} из {total}. Этой картинкой можно поделиться.",
    },
    {"key": "stage.image.title", "description": "Картинка: заголовок", "body": "Этап {stage} · {name}"},
    {"key": "stage.image.weeks", "description": "Картинка: какие недели", "body": "Недели {first}–{last}"},
    {"key": "stage.image.days", "description": "Картинка: заполненные дни", "body": "Дней заполнено: {done} из {total}"},
    {"key": "stage.image.done_times", "description": "Картинка: выполнения направления", "body": "выполнено {n} раз"},
    {"key": "stage.image.level", "description": "Картинка: уровень направления", "body": "уровень {n}"},
    {"key": "stage.image.checkpoints", "description": "Картинка: заголовок чек-поинтов", "body": "Чек-поинты этапа"},
    {"key": "stage.image.no_checkpoints", "description": "Картинка: чек-поинтов не было", "body": "Чек-поинты впереди"},
    {"key": "stage.image.points", "description": "Картинка: слово под очками", "body": "Очки"},
    {"key": "stage.image.status", "description": "Картинка: слово под статусом", "body": "Статус"},
    {"key": "stage.image.best_streak", "description": "Картинка: слово под лучшей серией", "body": "Лучшая серия"},
    {"key": "stage.image.freezes", "description": "Картинка: слово под заморозками", "body": "Заморозки"},
    {"key": "stage.image.brand", "description": "Картинка: подпись внизу", "body": "Натриум · бот привычек"},
    {
        "key": "survey.head",
        "description": "Шапка вопроса",
        "body": "<b>Опрос по итогам этапа {stage}</b> · вопрос {n} из {total}\n\n{question}",
    },
    {"key": "survey.done", "description": "Благодарность за ответы", "body": "Спасибо за ответы! Они помогают сделать программу лучше."},
    {"key": "survey.done.active", "description": "Концовка: доступ открыт бессрочно", "body": "✅ Доступ открыт."},
    {"key": "survey.done.until", "description": "Концовка: доступ открыт до даты", "body": "✅ Доступ открыт до {ends_on}."},
    {"key": "survey.done.expired", "description": "Концовка: доступ на паузе", "body": "⏸ Доступ на паузе. Прогресс сохранён, продолжим с того же места."},
    {"key": "survey.done.none", "description": "Концовка: доступа нет", "body": "🔒 Доступ к программе сейчас закрыт."},
    {"key": "survey.done.contact", "description": "Кому писать о доступе", "body": "По вопросам о доступе напиши {contact}."},
    {"key": "survey.done.coach", "description": "Ответ тем, кому нужен тренер", "body": "🤝 Поддержка тренера: напиши об этом, и мы подберём формат сопровождения."},
    {"key": "survey.cb_already", "description": "Всплывающее: уже отвечено", "body": "Уже отвечено."},
    {
        "key": "content.why",
        "description": "Карточка «Зачем»",
        "body": "💡 <b>Зачем: {emoji} {title}</b>\n\n{why}{materials}",
    },
    {
        "key": "content.how",
        "description": "Карточка «Как»",
        "body": "🛠 <b>Как: {emoji} {title}</b>{materials}{practice}",
    },
    {
        "key": "content.deep",
        "description": "Карточка «Глубже»",
        "body": "🔎 <b>Глубже: {emoji} {title}</b>\n\n{materials}",
    },
    {"key": "content.preparing", "description": "Материал ещё готовится", "body": "⏳ ещё не готов: {title}"},
    {"key": "content.empty", "description": "Карточка пока пустая", "body": "Материалы пока недоступны."},
    {"key": "content.deep_preparing", "description": "«Глубже»: материалы ещё готовятся", "body": "Материал ещё не готов."},
    {"key": "content.task", "description": "Строка «Задание»", "body": "<b>Задание:</b> {task}"},
    {"key": "content.prep", "description": "Строка «Подготовка»", "body": "<b>Подготовка:</b> {step}"},
    {"key": "content.plan_b", "description": "Строка «Если не получается»", "body": "<b>Если не получается:</b> {plan_b}"},
    {"key": "content.copy_note", "description": "Заголовок дополнений из канала", "body": "Дополнительные материалы из канала."},
    {"key": "content.podcast_about", "description": "Подкаст: о чём", "body": "о чём: {about}"},
    {"key": "content.from_time", "description": "Подкаст: с какой минуты", "body": "с {time}"},
]

BOT_TEXTS.extend(REWARDS_TEXTS)
BOT_TEXTS.extend(
    {"key": f"status.{key}", "description": f"Статус «{title}»", "body": title}
    for key, title in STATUS_TITLES.items()
)
for _key, _title, _condition in ACHIEVEMENT_TEXTS:
    BOT_TEXTS.append({"key": f"ach.{_key}.title", "description": f"Медаль «{_title}»: название", "body": _title})
    BOT_TEXTS.append({"key": f"ach.{_key}.condition", "description": f"Медаль «{_title}»: за что", "body": _condition})


# --- этап 04, фаза B: меню, статистика, достижения, библиотека, цели ------------------------------------------------
# {…} — подстановки; значения экранируются, готовые HTML-фрагменты приходят через raw.

MENU_TEXTS: list[tuple[str, str, str]] = [
    ("stats.legend", "Легенда календаря",
     "🟩 всё выполнено · 🟨 часть · 🟦 заполнено без выполнений · ⬜ не отмечено · ❄️ заморозка · ⏳ день открыт · ▫️ нет чек-листа или день не учтён"),
]

BOT_TEXTS.extend({"key": k, "description": d, "body": b} for k, d, b in MENU_TEXTS)

TRAINER_TEXTS = [
    ("trainer.screen", "Экран тренера со списком учеников",
     "<b>Ты подключён как тренер</b>\n\nУчеников: {count}\n{students}"),
    ("trainer.student_line", "Строка ученика в списке",
     "• {name}{username} — этап {stage} «{stage_name}», неделя {week}"),
    ("trainer.more", "Сколько учеников не показано", "…и ещё {count}"),
    ("trainer.stage_completed",
     "Ученик прошёл этап",
     "🏁 <b>Этап {stage} «{stage_name}» пройден</b>\nУченик: {student}{username}\n"
     "Выполнено дней: {done} из {total}.\n{access}"),
    ("trainer.access_active", "Доступ ученика открыт бессрочно", "Доступ открыт."),
    ("trainer.access_until", "Доступ ученика открыт до даты", "Доступ открыт до {ends_on}."),
    ("trainer.access_expired", "Доступ ученика на паузе", "Доступ на паузе."),
    ("trainer.access_none", "Доступ ученику не выдавался", "Доступ не выдавался."),
    ("trainer.survey_contact", "После опроса: кому из тренеров писать",
     "Твой тренер на связи: напиши {contact}."),
]

BOT_TEXTS.extend({"key": k, "description": d, "body": b} for k, d, b in TRAINER_TEXTS)

# Подписи Mini App (natrium/seed/app_texts.py): то же место в базе, описание — название для админки.
BOT_TEXTS.extend({"key": e["key"], "description": e["title"], "body": e["body"]} for e in APP_TEXTS)
