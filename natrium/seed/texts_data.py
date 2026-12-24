"""Черновые тексты бота из brief.md («Путь человека», «Текст „Как работает бот“»).

Тело — HTML-разметка Telegram. Плейсхолдеры {name} подставляет services/texts.py с экранированием.
Тон: на «ты», без родовых окончаний.
"""

BOT_TEXTS: list[dict[str, str]] = [
    {
        "key": "access.none",
        "description": "Статус: доступ ещё не выдавался. {contact_line} — строка с контактом или пусто",
        "body": "🔒 Доступ к программе пока не открыт.{contact_line}\nПока можно посмотреть, как работает бот.",
    },
    {
        "key": "access.active",
        "description": "Статус: доступ активен. {ends_on} — дата окончания",
        "body": "✅ Доступ открыт до {ends_on}.",
    },
    {
        "key": "access.expired",
        "description": "Статус: доступ закончился. {ends_on} — дата окончания, {contact_line} — контакт",
        "body": (
            "⏸ Доступ закончился {ends_on}. Чек-листы на паузе, прогресс сохранён — "
            "продолжим с того же места после продления.{contact_line}"
        ),
    },
    {
        "key": "access.contact_line",
        "description": "Подставляется в {contact_line}, если задан SUPPORT_CONTACT. {contact} — контакт",
        "body": "\nЧтобы получить или продлить доступ, напиши {contact}.",
    },
    {
        "key": "checklist.title.morning",
        "description": "Шапка чек-листа в утреннем режиме. {date} — отчётная дата («ср, 11 ноября»)",
        "body": "<b>Чек-лист за вчера · {date}</b>",
    },
    {
        "key": "checklist.title.evening",
        "description": "Шапка чек-листа в вечернем режиме. {date} — отчётная дата",
        "body": "<b>Чек-лист за сегодня · {date}</b>",
    },
    {
        "key": "checklist.closed",
        "description": "Подпись закрытого чек-листа (кнопок нет)",
        "body": "⏱ Срок отметки прошёл",
    },
    {
        "key": "checklist.summary",
        "description": (
            "Итог дня. {date} — отчётная дата, {done} из {total} — обязательные строки, "
            "{progress} — прогресс недели по направлениям (этап 04 добавит очки и серию)"
        ),
        "body": "<b>Итог дня · {date}</b>: сделано {done} из {total}\n\n{progress}",
    },
    {
        "key": "checklist.reminder",
        "description": "Напоминание о незаполненном чек-листе. {date} — отчётная дата",
        "body": "Чек-лист за {date} ещё ждёт отметок. Это минута, а серия держится на отметках, даже «не сегодня» считается.",
    },
    {
        "key": "checklist.none_open",
        "description": "Нет открытых чек-листов. {when} — когда придёт следующий, {report} — за какую дату",
        "body": "Открытых чек-листов сейчас нет. Следующий придёт {when} — за {report}.",
    },
    {
        "key": "checklist.cb_expired",
        "description": "Всплывающий ответ на поздний callback чек-листа",
        "body": "Срок отметки уже прошёл",
    },
    {
        "key": "checklist.cb_already",
        "description": "Всплывающий ответ на повторную отметку строки",
        "body": "Уже отмечено",
    },

    # --- этап 03: прогрессия ---------------------------------------------------------------------
    {
        "key": "progress.week.title",
        "description": "Итог недели: заголовок. {week}, {completed} заполненных дней из {days}",
        "body": "📊 <b>Итоги недели {week}</b>\nЗаполнено дней: {completed} из {days}.",
    },
    {
        "key": "progress.week.line",
        "description": "Итог недели: строка направления. {emoji}, {title}, {done} из {per_week}, {mark} (✅/▫️), {note} — готовый фрагмент",
        "body": "{emoji} {title}: <b>{done} из {per_week}</b> {mark}{note}",
    },
    {
        "key": "progress.week.note.plan_b",
        "description": "Итог недели: пометка о Плане Б",
        "body": "План Б",
    },
    {
        "key": "progress.week.note.holding",
        "description": "Итог недели: задание закреплено и ждёт нового",
        "body": "закреплено, ждёт нового задания",
    },
    {
        "key": "progress.week.note.prev",
        "description": "Итог недели: сравнение с прошлой неделей. {prev} — выполнений",
        "body": "на прошлой неделе: {prev}",
    },
    {
        "key": "progress.week.no_directions",
        "description": "Итог недели: нет заданий в чек-листе",
        "body": "На этой неделе заданий в чек-листе не было.",
    },
    {
        "key": "progress.week.changes_head",
        "description": "Итог недели: заголовок блока «что меняется»",
        "body": "<b>Что дальше</b>",
    },
    {
        "key": "progress.week.change.new_level",
        "description": "Итог недели: чек-поинт. {emoji}, {old} — закреплённое задание, {new} — новое",
        "body": "{emoji} Закреплено: «{old}». Новое задание: «{new}». Настрой его кнопкой в сообщении ниже, и оно появится в чек-листе со следующей недели.",
    },
    {
        "key": "progress.week.change.setup_pending",
        "description": "Итог недели: новое задание ждёт настройки. {emoji}, {new}",
        "body": "{emoji} Новое задание «{new}» ждёт настройки. Пока в чек-листе прежнее.",
    },
    {
        "key": "progress.week.change.maintenance",
        "description": "Итог недели: направление пройдено. {emoji}, {old}",
        "body": "{emoji} Направление пройдено! «{old}» ещё побудет в чек-листе, а потом станет привычкой — раз в неделю бот будет спрашивать, держится ли она.",
    },
    {
        "key": "progress.week.change.reconsolidated",
        "description": "Итог недели: привычка снова закреплена. {emoji}, {old}",
        "body": "{emoji} Привычка «{old}» снова закреплена. Прежнее задание вернётся со следующей недели.",
    },
    {
        "key": "progress.week.change.raise_frequency",
        "description": "Итог недели: можно поднять частоту. {emoji}",
        "body": "{emoji} Можно поднять частоту — вопрос в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.low_performance",
        "description": "Итог недели: две недели ниже половины цели. {emoji}",
        "body": "{emoji} Две недели подряд было непросто, и это нормально. Варианты облегчить задание — в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.accelerated_failed",
        "description": "Итог недели: ускорение не сработало. {emoji}",
        "body": "{emoji} Ускоренный путь не получился — идём обычным. Варианты — в отдельном сообщении.",
    },
    {
        "key": "progress.week.change.plan_b_return",
        "description": "Итог недели: План Б держится. {emoji}",
        "body": "{emoji} План Б получается две недели подряд. Можно вернуться к основному заданию — вопрос в отдельном сообщении.",
    },
    {
        "key": "progress.week.habits",
        "description": "Итог недели: напоминание про проверку привычек",
        "body": "🔁 Закреплённые привычки: отметь в сообщении ниже, держатся ли они.",
    },
    {
        "key": "progress.week.challenge",
        "description": "Итог недели: мини-челлендж закрытой недели. {week}, {text}",
        "body": "🎯 <b>Мини-челлендж недели {week}</b>\n{text}\nНеобязательно, за него +50 очков.",
    },
    {
        "key": "progress.btn.challenge",
        "description": "Кнопка «отметить челлендж»",
        "body": "Отметить челлендж",
    },
    {
        "key": "progress.week.stage",
        "description": "Итог этапа внутри итога недели. {stage}, {name}, {weeks}, {completed} из {days}",
        "body": "🏁 <b>Итоги этапа {stage}: «{name}»</b>\nНедель: {weeks}, заполнено дней: {completed} из {days}.",
    },
    {
        "key": "progress.stage.line",
        "description": "Итог этапа: выполнения по направлению. {emoji}, {title}, {done}",
        "body": "{emoji} {title}: {done} выполнений за этап",
    },
    {
        "key": "progress.stage.checkpoints",
        "description": "Итог этапа: закреплённые задания. {list}",
        "body": "✅ Закреплено на этапе: {list}.",
    },
    {
        "key": "progress.stage.no_checkpoints",
        "description": "Итог этапа: чек-поинтов не было",
        "body": "Чек-поинтов на этом этапе не было — это нормально, у каждого свой темп.",
    },
    {
        "key": "progress.stage.levels",
        "description": "Итог этапа: текущий уровень направления. {emoji}, {title}, {position}",
        "body": "{emoji} {title}: сейчас уровень {position}",
    },
    {
        "key": "progress.stage.goals",
        "description": "Итог этапа: цель человека. {goal}",
        "body": "🎯 Твоя цель: {goal}",
    },
    {
        "key": "progress.offer.raise_frequency",
        "description": "Предложение поднять частоту. {head} — шапка задания, {freq} — текущая, {target} — цель уровня",
        "body": "{head}\n\nДве недели подряд получается {freq}. Можно сделать шаг к цели уровня ({target}). Какую частоту берём со следующей недели?",
    },
    {
        "key": "progress.offer.low_performance",
        "description": "Предложение при двух слабых неделях. {head}, {freq}, {plan_b} — текст Плана Б",
        "body": "{head}\n\nДве недели подряд меньше половины от {freq}. Так бывает, без упрёков. Как поступим?\n\nПлан Б — облегчённая версия: {plan_b}.",
    },
    {
        "key": "progress.offer.accelerated_failed",
        "description": "Предложение после неудачной ускоренной недели. {head}, {target}",
        "body": "{head}\n\nУскоренная неделя не получилась, возвращаемся к обычным правилам. Остаёмся на цели ({target}) или берём частоту пониже?",
    },
    {
        "key": "progress.offer.plan_b_return",
        "description": "Предложение вернуться с Плана Б. {head}, {freq}",
        "body": "{head}\n\nПлан Б получается две недели подряд. Возвращаемся к основному заданию ({freq}) или остаёмся на облегчённом?",
    },
    {
        "key": "progress.offer.habit_slipping",
        "description": "Привычка два раза подряд не держится. {head}",
        "body": "{head}\n\nПривычка две недели подряд не держится. Это поправимо. Можно посмотреть советы или вернуть задание в чек-лист — текущее задание направления подождёт, а его прогресс сохранится.",
    },
    {"key": "progress.opt.keep", "description": "Кнопка: оставить цель", "body": "Оставить цель"},
    {"key": "progress.opt.stay", "description": "Кнопка: оставить как есть", "body": "Оставить как есть"},
    {"key": "progress.opt.plan_b", "description": "Кнопка: взять План Б", "body": "Взять План Б"},
    {"key": "progress.opt.main", "description": "Кнопка: вернуться к основному заданию", "body": "Вернуться к основному"},
    {"key": "progress.opt.tips", "description": "Кнопка: советы", "body": "Советы"},
    {"key": "progress.opt.return", "description": "Кнопка: вернуть привычку", "body": "Вернуть привычку"},
    {"key": "progress.when.now", "description": "Изменение действует уже на этой неделе", "body": "уже на этой неделе"},
    {"key": "progress.when.next_week", "description": "Изменение действует со следующей недели", "body": "со следующей недели"},
    {
        "key": "progress.settled.f",
        "description": "Итог ответа: частота выбрана. {freq}, {when}",
        "body": "✅ Частота: {freq}, {when}.",
    },
    {
        "key": "progress.settled.keep",
        "description": "Итог ответа: оставили цель",
        "body": "✅ Остаёмся на цели уровня. Продолжаем.",
    },
    {
        "key": "progress.settled.stay",
        "description": "Итог ответа: оставили как есть",
        "body": "✅ Оставляем как есть. Продолжаем.",
    },
    {
        "key": "progress.settled.plan_b",
        "description": "Итог ответа: взят План Б. {plan_b}, {when}",
        "body": "✅ План Б: {plan_b}. Действует {when}. Вернуться к основному можно, когда станет проще.",
    },
    {
        "key": "progress.settled.main",
        "description": "Итог ответа: вернулись к основному. {when}",
        "body": "✅ Возвращаемся к основному заданию {when}.",
    },
    {
        "key": "progress.settled.return",
        "description": "Итог ответа: привычка возвращается в чек-лист. {when}",
        "body": "✅ Привычка вернётся в чек-лист {when}. Текущее задание направления подождёт, его прогресс сохранится.",
    },
    {
        "key": "progress.settled.return_denied",
        "description": "Возврат привычки невозможен: в направлении уже есть ожидающее или отложенное задание",
        "body": "Сейчас вернуть привычку не получится: в этом направлении уже есть задание, которое ждёт настройки или возврата. Попробуй после настройки.",
    },
    {
        "key": "progress.tips",
        "description": "Советы по привычке. {head} — шапка, {why} — «зачем», {materials} — список материалов",
        "body": "{head}\n\n<b>Зачем это нужно</b>\n{why}\n\n<b>Материалы</b>\n{materials}",
    },
    {
        "key": "progress.tips.no_materials",
        "description": "Советы: материалов нет",
        "body": "• Материалы для этого задания ещё не готовы.",
    },
    {
        "key": "progress.checkpoint",
        "description": "Чек-поинт. {emoji}, {direction}, {old} — закреплённое, {new}, {task} — новое задание, {goal_line} — цель",
        "body": "🎉 <b>Чек-поинт!</b> {emoji} {direction}: задание «{old}» закреплено.{goal_line}\n\nНовое задание: <b>{new}</b>\n{task}\n\nНастрой его — оно появится в чек-листе со следующей недели.",
    },
    {
        "key": "progress.checkpoint_goal",
        "description": "Чек-поинт: цель человека. {goal}",
        "body": "\n🎯 Твоя цель: {goal}",
    },
    {
        "key": "progress.direction_done",
        "description": "Направление пройдено. {emoji}, {direction}, {old}, {goal_line}",
        "body": "🏆 <b>Направление «{direction}» пройдено!</b> {emoji} Задание «{old}» закреплено.{goal_line}\n\nДальше направление переходит в режим поддержания: раз в неделю бот спрашивает, держится ли привычка.",
    },
    {
        "key": "progress.program_done",
        "description": "Все направления пройдены",
        "body": "🌟 Все три направления пройдены! Остаются проверки привычек и мини-челленджи недели.",
    },
    {
        "key": "progress.btn.setup",
        "description": "Кнопка: настроить новое задание",
        "body": "Настроить новое задание",
    },
    {
        "key": "progress.habits.head",
        "description": "Проверка закреплённых привычек: заголовок",
        "body": "🔁 <b>Закреплённые привычки</b>\nДержится ли это сейчас?",
    },
    {
        "key": "progress.habits.item",
        "description": "Проверка привычек: строка. {n}, {emoji}, {title}",
        "body": "{n}. {emoji} {title}",
    },
    {"key": "progress.habits.yes", "description": "Проверка привычек: ответ «да»", "body": "— держится ✅"},
    {"key": "progress.habits.sometimes", "description": "Проверка привычек: ответ «иногда»", "body": "— иногда 🔸"},
    {"key": "progress.habits.no", "description": "Проверка привычек: ответ «нет»", "body": "— не держится ➖"},
    {"key": "progress.btn.habit_y", "description": "Кнопка привычки: держится. {n}", "body": "{n} · Да"},
    {"key": "progress.btn.habit_s", "description": "Кнопка привычки: иногда. {n}", "body": "{n} · Иногда"},
    {"key": "progress.btn.habit_n", "description": "Кнопка привычки: нет. {n}", "body": "{n} · Нет"},
    {
        "key": "progress.cb_expired",
        "description": "Алерт: предложение уже неактуально",
        "body": "Это предложение уже неактуально.",
    },
    {
        "key": "progress.cb_already",
        "description": "Алерт: ответ уже сохранён",
        "body": "Ответ уже сохранён.",
    },
    {
        "key": "progress.cb_challenge_done",
        "description": "Алерт: челлендж отмечен",
        "body": "Челлендж отмечен! 🎯",
    },
    {
        "key": "progress.cb_challenge_unavailable",
        "description": "Алерт: этот челлендж уже неактуален",
        "body": "Этот челлендж уже неактуален.",
    },
    {
        "key": "progress.cb_challenge_already",
        "description": "Алерт: челлендж уже отмечен",
        "body": "Уже отмечено.",
    },
    {
        "key": "progress.btn.challenge_done",
        "description": "Кнопка после отметки челленджа",
        "body": "✅ Челлендж выполнен",
    },
    {
        "key": "progress.pending_setup",
        "description": "Повторное открытие: новое задание ждёт настройки. {emoji}, {title}",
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
        "description": "Итог дня: очки. {points} — за день, {total} — всего, {status} — статус",
        "body": "⭐ +{points} за день · всего {total} · {status}",
    },
    {
        "key": "rewards.summary.streak",
        "description": "Итог дня: серия. {streak} {days} — серия, {best} — лучшая, {freezes} — заморозки",
        "body": "🔥 {streak} {days} · лучшая {best} · ❄️ {freezes}",
    },
    {
        "key": "rewards.summary.checkpoint",
        "description": "Итог дня: до чек-поинта. {list} — по направлениям через « · »",
        "body": "До чек-поинта: {list}",
    },
    {
        "key": "rewards.cp.weeks",
        "description": "До чек-поинта: осталось недель на цели. {emoji}, {weeks} {unit}",
        "body": "{emoji} {weeks} {unit}",
    },
    {
        "key": "rewards.cp.raise",
        "description": "До чек-поинта: нужна целевая частота. {emoji}, {target} — цель уровня",
        "body": "{emoji} сначала частота до {target} в неделю",
    },
    {
        "key": "rewards.cp.plan_b",
        "description": "До чек-поинта: идёт План Б. {emoji}",
        "body": "{emoji} после Плана Б",
    },
    {
        "key": "rewards.achievement",
        "description": "Новое достижение. {icon} — значок, {title} — название, {condition} — условие",
        "body": "{icon} <b>Новое достижение: {title}</b>\n{condition}",
    },
    {
        "key": "rewards.milestone",
        "description": "Веха серии (сообщение с эффектом 🎉). {n} {days}; {achievement} — строка достижения или пусто",
        "body": "🎉 <b>{n} {days} подряд!</b>\nСерия растёт: каждый отмеченный день на счету.{achievement}",
    },
    {
        "key": "rewards.freeze_used",
        "description": "Серию спасла заморозка. {left} — сколько заморозок осталось",
        "body": "❄️ Вчера серию спасла заморозка, осталась {left}.",
    },
    {
        "key": "rewards.freeze_used_last",
        "description": "Серию спасла последняя заморозка",
        "body": "❄️ Вчера серию спасла заморозка. Запас закончился, новая придёт за идеальную неделю.",
    },
    {
        "key": "rewards.status_reached",
        "description": "Новый статус (сообщение с эффектом 🎉). {status} — название, {points} — очки",
        "body": "🎉 <b>Новый статус: {status}</b>\nНабрано {points} очков. Продолжай в том же ритме.",
    },
    {
        "key": "rewards.week.points",
        "description": "Итог недели: очки. {points} — за неделю, {total} — всего, {status} — статус",
        "body": "⭐ +{points} за неделю · всего {total} · {status}",
    },
    {
        "key": "rewards.week.streak",
        "description": "Итог недели: серия. {streak} {days}, {best} — лучшая, {freezes} — заморозки",
        "body": "🔥 {streak} {days} · лучшая {best} · ❄️ {freezes}",
    },
    {
        "key": "rewards.week.freeze",
        "description": "Итог недели: заморозка за идеальную неделю. {freezes} — запас",
        "body": "❄️ За идеальную неделю — новая заморозка. Запас: {freezes}.",
    },
    {
        "key": "rewards.week.freeze_capped",
        "description": "Итог недели: идеальная неделя, запас заморозок уже полный. {freezes} — запас",
        "body": "❄️ Идеальная неделя! Запас заморозок уже полный: {freezes}.",
    },
    {
        "key": "stage.caption",
        "description": "Подпись к картинке итогов этапа. {stage}, {name} — этап, {done} из {total} — заполненные дни",
        "body": "<b>Итоги этапа {stage}: {name}</b>\nДней заполнено: {done} из {total}. Этой картинкой можно поделиться.",
    },
    {"key": "stage.image.title", "description": "Картинка этапа: заголовок. {stage}, {name}", "body": "Этап {stage} · {name}"},
    {"key": "stage.image.weeks", "description": "Картинка этапа: подзаголовок. {first}, {last} — недели", "body": "Недели {first}–{last}"},
    {"key": "stage.image.days", "description": "Картинка этапа: дни. {done} из {total}", "body": "Дней заполнено: {done} из {total}"},
    {"key": "stage.image.done_times", "description": "Картинка этапа: выполнения направления. {n}", "body": "выполнено {n} раз"},
    {"key": "stage.image.level", "description": "Картинка этапа: уровень направления. {n}", "body": "уровень {n}"},
    {"key": "stage.image.checkpoints", "description": "Картинка этапа: заголовок списка чек-поинтов", "body": "Чек-поинты этапа"},
    {"key": "stage.image.no_checkpoints", "description": "Картинка этапа: чек-поинтов не было", "body": "Чек-поинты впереди"},
    {"key": "stage.image.points", "description": "Картинка этапа: подпись очков", "body": "Очки"},
    {"key": "stage.image.status", "description": "Картинка этапа: подпись статуса", "body": "Статус"},
    {"key": "stage.image.best_streak", "description": "Картинка этапа: подпись лучшей серии", "body": "Лучшая серия"},
    {"key": "stage.image.freezes", "description": "Картинка этапа: подпись заморозок", "body": "Заморозки"},
    {"key": "stage.image.brand", "description": "Картинка этапа: подпись внизу", "body": "Натриум · бот привычек"},
    {
        "key": "survey.head",
        "description": "Опрос этапа: шапка вопроса. {stage}, {n} из {total}; {question} — текст вопроса",
        "body": "<b>Опрос по итогам этапа {stage}</b> · вопрос {n} из {total}\n\n{question}",
    },
    {"key": "survey.q.mood", "description": "Опрос: вопрос 1", "body": "Как прошёл этап?"},
    {"key": "survey.q.hardest", "description": "Опрос: вопрос 2", "body": "Что было труднее всего?"},
    {"key": "survey.q.coach", "description": "Опрос: вопрос 3", "body": "Нужна ли поддержка тренера?"},
    {"key": "survey.q.renew", "description": "Опрос: вопрос 4", "body": "Хочешь продолжить программу?"},
    {"key": "survey.opt.mood.great", "description": "Опрос: ответ", "body": "Отлично"},
    {"key": "survey.opt.mood.ok", "description": "Опрос: ответ", "body": "Нормально"},
    {"key": "survey.opt.mood.hard", "description": "Опрос: ответ", "body": "Было тяжело"},
    {"key": "survey.opt.hardest.nutrition", "description": "Опрос: ответ", "body": "🥦 Питание"},
    {"key": "survey.opt.hardest.sleep", "description": "Опрос: ответ", "body": "😴 Сон"},
    {"key": "survey.opt.hardest.activity", "description": "Опрос: ответ", "body": "🚶 Активность"},
    {"key": "survey.opt.hardest.time", "description": "Опрос: ответ", "body": "⏱ Не хватало времени"},
    {"key": "survey.opt.hardest.nothing", "description": "Опрос: ответ", "body": "Ничего, всё шло легко"},
    {"key": "survey.opt.coach.yes", "description": "Опрос: ответ", "body": "Да, нужна"},
    {"key": "survey.opt.coach.maybe", "description": "Опрос: ответ", "body": "Возможно"},
    {"key": "survey.opt.coach.no", "description": "Опрос: ответ", "body": "Нет"},
    {"key": "survey.opt.renew.yes", "description": "Опрос: ответ", "body": "Да, продолжаю"},
    {"key": "survey.opt.renew.think", "description": "Опрос: ответ", "body": "Пока думаю"},
    {"key": "survey.opt.renew.no", "description": "Опрос: ответ", "body": "Нет"},
    {"key": "survey.done", "description": "Опрос завершён: благодарность", "body": "Спасибо за ответы! Они помогают сделать программу лучше."},
    {"key": "survey.done.active", "description": "Опрос завершён: доступ активен. {ends_on}", "body": "✅ Доступ открыт до {ends_on}."},
    {"key": "survey.done.expired", "description": "Опрос завершён: доступ закончился. {ends_on}", "body": "⏸ Доступ закончился {ends_on}. Прогресс сохранён, продолжим с того же места после продления."},
    {"key": "survey.done.none", "description": "Опрос завершён: доступа нет", "body": "🔒 Доступ к программе сейчас закрыт."},
    {"key": "survey.done.contact", "description": "Опрос завершён: как продлить. {contact}", "body": "Продление делает администратор: напиши {contact}."},
    {"key": "survey.done.no_contact", "description": "Опрос завершён: как продлить, контакт не задан", "body": "Продление делает администратор программы."},
    {"key": "survey.done.coach", "description": "Опрос завершён: ответ «нужен тренер»", "body": "🤝 Поддержка тренера: напиши об этом при продлении, и мы подберём формат сопровождения."},
    {"key": "survey.cb_already", "description": "Опрос: повторное нажатие", "body": "Уже отвечено."},
    {
        "key": "content.why",
        "description": "Карточка «Зачем». {emoji}, {title} — направление и уровень; {why} — почему это важно; {materials} — исследования или пусто",
        "body": "💡 <b>Зачем: {emoji} {title}</b>\n\n{why}{materials}",
    },
    {
        "key": "content.how",
        "description": "Карточка «Как». {emoji}, {title}; {materials} — материалы; {practice} — задание, подготовка, план Б",
        "body": "🛠 <b>Как: {emoji} {title}</b>{materials}{practice}",
    },
    {
        "key": "content.deep",
        "description": "Карточка «Глубже». {emoji}, {title}; {materials} — посты, подкасты или пометка «ещё не готов»",
        "body": "🔎 <b>Глубже: {emoji} {title}</b>\n\n{materials}",
    },
    {"key": "content.preparing", "description": "Материал ещё не готов. {title}", "body": "⏳ ещё не готов: {title}"},
    {"key": "content.empty", "description": "Карточка без текста и материалов", "body": "Материалы пока недоступны."},
    {"key": "content.deep_preparing", "description": "Для карточки «Глубже» нет готовых материалов", "body": "Материал ещё не готов."},
    {"key": "content.task", "description": "Карточка «Как»: задание. {task}", "body": "<b>Задание:</b> {task}"},
    {"key": "content.prep", "description": "Карточка «Как»: подготовительный шаг. {step}", "body": "<b>Подготовка:</b> {step}"},
    {"key": "content.plan_b", "description": "Карточка «Как»: если не получается. {plan_b}", "body": "<b>Если не получается:</b> {plan_b}"},
    {"key": "content.copy_note", "description": "Карточка «Глубже»: дополнения из канала", "body": "Дополнительные материалы из канала."},
    {"key": "content.podcast_about", "description": "Подкаст: о чём. {about}", "body": "о чём: {about}"},
    {"key": "content.from_time", "description": "Подкаст: таймкод. {time}", "body": "с {time}"},
]

BOT_TEXTS.extend(REWARDS_TEXTS)
BOT_TEXTS.extend(
    {"key": f"status.{key}", "description": "Название статуса по очкам (Старт 0, В ритме 500, Уверенный шаг 1 500, "
                                            "Образ жизни 3 500, Легенда Натриума 6 000)", "body": title}
    for key, title in STATUS_TITLES.items()
)
for _key, _title, _condition in ACHIEVEMENT_TEXTS:
    BOT_TEXTS.append({"key": f"ach.{_key}.title", "description": "Название достижения", "body": _title})
    BOT_TEXTS.append({"key": f"ach.{_key}.condition", "description": "Условие достижения", "body": _condition})


# --- этап 04, фаза B: меню, статистика, достижения, библиотека, цели ------------------------------------------------
# {…} — подстановки; значения экранируются, готовые HTML-фрагменты приходят через raw.

MENU_TEXTS: list[tuple[str, str, str]] = [
    ("stats.legend", "Легенда календаря",
     "🟩 всё выполнено · 🟨 часть · 🟦 заполнено без выполнений · ⬜ не отмечено · ❄️ заморозка · ⏳ день открыт · ▫️ нет чек-листа"),
]

BOT_TEXTS.extend({"key": k, "description": d, "body": b} for k, d, b in MENU_TEXTS)

TRAINER_TEXTS = [
    ("trainer.screen", "Экран тренера. {count} — число учеников, {students} — список",
     "<b>Ты подключён как тренер</b>\n\nУчеников: {count}\n{students}"),
    ("trainer.student_line", "Строка списка учеников. {name}, {username}, {stage}, {stage_name}, {week}",
     "• {name}{username} — этап {stage} «{stage_name}», неделя {week}"),
    ("trainer.more", "Список учеников обрезан. {count} — сколько не показано", "…и ещё {count}"),
    ("trainer.stage_completed",
     "Тренеру: этап пройден. {student}, {username}, {stage}, {stage_name}, {done}, {total}, {access}",
     "🏁 <b>Этап {stage} «{stage_name}» пройден</b>\nУченик: {student}{username}\n"
     "Выполнено дней: {done} из {total}.\n{access}"),
    ("trainer.access_active", "Тренеру: доступ ученика открыт. {ends_on}", "Доступ открыт до {ends_on}."),
    ("trainer.access_expired", "Тренеру: доступ ученика закончился. {ends_on}", "Доступ закончился {ends_on}."),
    ("trainer.access_none", "Тренеру: доступ ученика не выдавался", "Доступ не выдавался."),
    ("trainer.access_contact", "Статус доступа: продление через тренера. {contact}",
     "\nПродление через тренера: напиши {contact}."),
    ("trainer.survey_contact", "Опрос завершён: продление через тренера. {contact}",
     "Продление через тренера: напиши {contact}."),
]

BOT_TEXTS.extend({"key": k, "description": d, "body": b} for k, d, b in TRAINER_TEXTS)
