"""Черновые тексты бота из brief.md («Путь человека», «Текст „Как работает бот“»).

Тело — HTML-разметка Telegram. Плейсхолдеры {name} подставляет services/texts.py с экранированием.
Тон: на «ты», без родовых окончаний.
"""

BOT_TEXTS: list[dict[str, str]] = [
    {
        "key": "start.welcome",
        "description": "Приветствие на /start: что делает бот и сколько это займёт",
        "body": (
            "Привет! Это бот привычек <b>Натриума</b>.\n\n"
            "Бот ведёт по трём направлениям: питание, сон и активность. В каждом одно задание, "
            "новое появляется, когда предыдущее стало привычкой.\n\n"
            "Настройка займёт около минуты, дальше — 1–2 минуты в день на чек-лист."
        ),
    },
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
        "key": "onboarding.entry",
        "description": "Точка входа в настройку для пользователя с активным доступом. {ends_on} — дата окончания",
        "body": (
            "Доступ открыт до {ends_on}.\n\n"
            "Настроим бота: часовой пояс, время чек-листа, цели и первые три задания. Это займёт около минуты."
        ),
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
        "key": "checklist.not_set_up",
        "description": "Чек-лист запрошен до завершения настройки",
        "body": "Сначала настроим бота: нажми «Настроить» после /start.",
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
    {
        "key": 'start.back',
        "description": 'Приветствие настроенному пользователю на /start; статус доступа добавляется ниже',
        "body": 'С возвращением! Чек-лист, настройки и помощь — в меню внизу.',
    },
    {
        "key": 'onboarding.tz',
        "description": 'Шаг 1: часовой пояс. {tz} — например «Москва (UTC+3)»',
        "body": 'Часовой пояс: {tz}\n\nПо нему считается время чек-листа.',
    },
    {
        "key": 'onboarding.tz_pick',
        "description": 'Шаг 1: выбор часового пояса из списка',
        "body": 'Выбери свой часовой пояс.',
    },
    {
        "key": 'onboarding.tz_other',
        "description": 'Просьба ввести название часового пояса',
        "body": 'Напиши название пояса в формате Europe/Moscow или Asia/Tomsk.',
    },
    {
        "key": 'onboarding.bad_timezone',
        "description": 'Неверное название часового пояса',
        "body": 'Такого часового пояса не нашёл. Напиши в формате Europe/Moscow или выбери из списка.',
    },
    {
        "key": 'onboarding.mode',
        "description": 'Шаг 2: выбор режима чек-листа',
        "body": 'За какой день отмечаться?\n\n<b>Утром за вчера</b> (рекомендуем). Утром вчерашний день уже закончен, и отметить его проще, чем вечером, когда ещё не всё сделано и хочется отдыхать.\n\n<b>Вечером за сегодня.</b> Чек-лист придёт в конце дня, отметить можно до 12:00 следующего дня.',
    },
    {
        "key": 'onboarding.time',
        "description": 'Шаг 3: запрос времени. {range} — допустимый диапазон',
        "body": 'Напиши удобное время, например 8:30. Подойдёт время в диапазоне {range}.',
    },
    {
        "key": 'onboarding.bad_time',
        "description": 'Время не разобрано',
        "body": 'Не получилось разобрать время. Напиши, например, 8:30 или 21.',
    },
    {
        "key": 'onboarding.time_out_of_range',
        "description": 'Время вне диапазона режима. {range} — допустимый диапазон',
        "body": 'В этом режиме чек-лист может приходить в диапазоне {range}. Напиши другое время.',
    },
    {
        "key": 'onboarding.time_morning',
        "description": 'Итог шага «время» (вопрос правится в эту строку), утренний режим. {time} — время',
        "body": '⏰ Время чек-листа: {time}, приходит утром за вчера. Поменять режим и время можно в любой момент в настройках.',
    },
    {
        "key": 'onboarding.time_evening',
        "description": 'Итог шага «время» (вопрос правится в эту строку), вечерний режим. {time} — время',
        "body": '⏰ Время чек-листа: {time}, приходит вечером за сегодня. Поменять режим и время можно в любой момент в настройках.',
    },
    {
        "key": 'onboarding.goal_long',
        "description": 'Шаг 4: долгосрочная цель',
        "body": 'Напиши свою долгосрочную цель своими словами: чего хочешь добиться за полгода или год. Можно пропустить.',
    },
    {
        "key": 'onboarding.goal_short',
        "description": 'Шаг 4: краткосрочная цель',
        "body": 'Теперь краткосрочная цель: чего хочешь добиться в ближайшие недели. Можно пропустить.',
    },
    {
        "key": 'onboarding.goal_too_long',
        "description": 'Цель длиннее 500 символов',
        "body": 'Получилось длинновато. Уложись, пожалуйста, в 500 символов.',
    },
    {
        "key": 'onboarding.tasks_intro',
        "description": 'Переход к карточкам заданий',
        "body": 'Теперь три первых задания, по одному в каждом направлении. Настроим каждое.',
    },
    {
        "key": 'onboarding.card',
        "description": 'Карточка задания. {head} — заголовок; {task}, {why} — тексты уровня; {extra} — подсказки',
        "body": '{head}\n\n<b>Что делать.</b> {task}\n<b>Зачем.</b> {why}{tip}{checkpoint}{extra}',
    },
    {
        "key": 'onboarding.card_tip',
        "description": 'Блок подсказки в карточке. {tip} — подготовительный шаг как способ встроить',
        "body": '\n\n<b>Как встроить в свой день.</b> {tip}',
    },
    {
        "key": 'onboarding.card_checkpoint',
        "description": 'Блок чек-поинта в карточке. {goal} — цель уровня',
        "body": '\n\n<b>Как дойти до чек-поинта.</b> Держи цель ({goal}) 2 недели подряд. С кнопкой «Уже делаю это» хватит 1 недели.',
    },
    {
        "key": 'onboarding.already_hint',
        "description": 'Подсказка к кнопке «Уже делаю это»',
        "body": 'если это у тебя уже получается, проверим за неделю и пойдём дальше',
    },
    {
        "key": 'onboarding.freq_daily',
        "description": 'Выбор частоты ежедневного задания. {target} — цель',
        "body": 'С какой частоты начнёшь? Цель уровня — {target} из 7 дней.',
    },
    {
        "key": 'onboarding.freq_weekly',
        "description": 'Выбор цели недельного задания',
        "body": 'Сколько раз в неделю будешь это делать?',
    },
    {
        "key": 'onboarding.days_daily',
        "description": 'Выбор дней для ежедневного задания. {need} — своя частота',
        "body": 'Выбери дни, на которые планируешь это делать (не меньше {need}). Отметить можно в любой день.',
    },
    {
        "key": 'onboarding.days_weekly',
        "description": 'Выбор дней недельного задания. {need} — сколько дней',
        "body": 'Выбери дни выполнения: ровно {need}.',
    },
    {
        "key": 'onboarding.days_too_few',
        "description": 'Всплывающая ошибка: мало дней. {need} — своя частота',
        "body": 'Выбери не меньше {need} дней',
    },
    {
        "key": 'onboarding.days_not_exact',
        "description": 'Всплывающая ошибка: число дней недельного задания. {need} — сколько нужно',
        "body": 'Выбери ровно {need} дней',
    },
    {
        "key": 'onboarding.param_wake_window_start',
        "description": 'Запрос начала окна подъёма. {minutes} — длина окна в минутах',
        "body": 'Во сколько начинается твоё окно подъёма? Напиши время, например 7:00. Окно — {duration} от этого времени.',
    },
    {
        "key": 'onboarding.param_generic',
        "description": 'Запрос параметра уровня. {label} — название параметра',
        "body": '{label}. Напиши время, например 23:00.',
    },
    {
        "key": 'onboarding.prep',
        "description": 'Подготовительный шаг (кнопки «Сделано» и «Пропустить»). {step} — текст шага',
        "body": '<b>Подготовительный шаг (+20 очков)</b>\n{step}',
    },
    {
        "key": 'onboarding.card_done',
        "description": 'Итог карточки, первая строка (карточка правится в итог). {title} — название задания',
        "body": '✅ Настроено: {title}',
    },
    {
        "key": 'onboarding.tz_done',
        "description": 'Итог шага «часовой пояс» (вопрос правится в эту строку). {tz} — например «Москва (UTC+3)»',
        "body": '🌍 Часовой пояс: {tz}',
    },
    {
        "key": 'onboarding.mode_done_morning',
        "description": 'Итог шага «режим»: утренний',
        "body": 'Режим: утром за вчера',
    },
    {
        "key": 'onboarding.mode_done_evening',
        "description": 'Итог шага «режим»: вечерний',
        "body": 'Режим: вечером за сегодня',
    },
    {
        "key": 'onboarding.goal_long_done',
        "description": 'Итог шага «долгосрочная цель». {goal} — текст человека',
        "body": '🎯 Цель на год: {goal}',
    },
    {
        "key": 'onboarding.goal_short_done',
        "description": 'Итог шага «краткосрочная цель». {goal} — текст человека',
        "body": '🎯 Цель на ближайшие недели: {goal}',
    },
    {
        "key": 'onboarding.goal_long_skipped',
        "description": 'Итог пропущенной долгосрочной цели',
        "body": 'Цель на год: пропущено',
    },
    {
        "key": 'onboarding.goal_short_skipped',
        "description": 'Итог пропущенной краткосрочной цели',
        "body": 'Цель на ближайшие недели: пропущено',
    },
    {
        "key": 'onboarding.card_done_freq',
        "description": 'Итог карточки: частота. {n} — число, {times} — «раз/раза»',
        "body": '{n} {times} в неделю',
    },
    {
        "key": 'onboarding.days_already_hint',
        "description": 'Шаг дней недельного задания: подсказка про «Уже делаю это»',
        "body": 'Если это у тебя уже получается, нажми «Уже делаю это»: хватит одной недели.',
    },
    {
        "key": 'onboarding.days_already',
        "description": 'Шаг дней недельного задания: «Уже делаю это» нажато',
        "body": '✅ Отмечено «Уже делаю это»: проверим за неделю и пойдём дальше.',
    },
    {
        "key": 'onboarding.card_done_already',
        "description": 'Итог карточки: вместо частоты, если нажато «Уже делаю это»',
        "body": 'Уже делаю это — проверим за неделю',
    },
    {
        "key": 'onboarding.card_done_plan',
        "description": 'Итог карточки: вторая строка. {freq} — частота, {days} — дни недели («вт, чт, пт, сб»)',
        "body": '{freq} · {days}',
    },
    {
        "key": 'onboarding.card_done_wake_window',
        "description": 'Итог карточки: окно подъёма. {time} — начало окна',
        "body": 'Окно подъёма: с {time}',
    },
    {
        "key": 'onboarding.card_done_param',
        "description": 'Итог карточки: другой параметр. {label} — название, {time} — значение',
        "body": '{label}: {time}',
    },
    {
        "key": 'onboarding.card_done_prep_done',
        "description": 'Итог карточки: подготовительный шаг сделан',
        "body": 'Подготовительный шаг: сделан, +20 очков',
    },
    {
        "key": 'onboarding.card_done_prep_skipped',
        "description": 'Итог карточки: подготовительный шаг пропущен (очки не начисляются)',
        "body": 'Подготовительный шаг: пропущен',
    },
    {
        "key": 'onboarding.done',
        "description": 'Финал онбординга. {when} — «сегодня в 8:30», {report} — отчётная дата',
        "body": 'Готово! Первый чек-лист придёт {when} — за {report}.\n\nЧек-лист, настройки и помощь — в меню внизу.',
    },
    {
        "key": 'onboarding.resumed',
        "description": 'Повторный вход в начатую настройку: строка над перенесённым вниз текущим вопросом',
        "body": '↩️ Продолжаем настройку с того места, где остановились.',
    },
    {
        "key": 'onboarding.already_configured',
        "description": '«Начать»/«Настроить» после завершения. Следующий чек-лист добавляется ниже',
        "body": 'Бот уже настроен.',
    },
    {
        "key": 'settings.title',
        "description": 'Экран настроек. {mode}, {time}, {tz}, {reminders} — текущие значения',
        "body": '<b>⚙️ Настройки</b>\n\nРежим: {mode}\nВремя: {time}\nЧасовой пояс: {tz}\nНапоминания: {reminders}',
    },
    {
        "key": 'settings.mode_morning',
        "description": 'Название утреннего режима',
        "body": 'утром за вчера',
    },
    {
        "key": 'settings.mode_evening',
        "description": 'Название вечернего режима',
        "body": 'вечером за сегодня',
    },
    {
        "key": 'settings.on',
        "description": 'Напоминания включены',
        "body": 'включены',
    },
    {
        "key": 'settings.off',
        "description": 'Напоминания выключены',
        "body": 'выключены',
    },
    {
        "key": 'settings.mode_pick',
        "description": 'Выбор режима в настройках',
        "body": 'За какой день отмечаться?',
    },
    {
        "key": 'settings.time_ask',
        "description": 'Запрос времени в настройках. {range} — допустимый диапазон',
        "body": 'Напиши новое время, например 8:30. Подойдёт время в диапазоне {range}.',
    },
    {
        "key": 'settings.time_ask_mode',
        "description": 'Смена режима требует нового времени. {range} — диапазон нового режима',
        "body": 'Для этого режима нужно другое время в диапазоне {range}. Напиши, например, 21:00. Режим поменяется вместе с временем.',
    },
    {
        "key": 'settings.saved',
        "description": 'Настройка сохранена',
        "body": ' Сохранено.',
    },
    {
        "key": 'settings.next',
        "description": 'Следующий чек-лист после смены настроек. {when} — когда, {report} — за какую дату',
        "body": 'Следующий чек-лист придёт {when} — за {report}.',
    },
    {
        "key": 'settings.next_now',
        "description": 'Чек-лист уже можно выдать. {report} — за какую дату',
        "body": 'Следующий чек-лист придёт в ближайшую минуту — за {report}.',
    },
    {
        "key": 'settings.reminders_on',
        "description": 'Подтверждение включения напоминаний',
        "body": 'Напоминания включены.',
    },
    {
        "key": 'settings.reminders_off',
        "description": 'Подтверждение выключения напоминаний',
        "body": 'Напоминания выключены.',
    },
    {
        "key": "how.1",
        "description": "«Как работает бот», экран 1",
        "body": "У тебя три направления: питание, сон и активность. В каждом одно задание. Новое появляется, когда предыдущее стало привычкой.",
    },
    {
        "key": "how.2",
        "description": "«Как работает бот», экран 2",
        "body": "Каждый день в выбранное тобой время приходит чек-лист. Отмечай каждое задание. Отметка «не сегодня» лучше пропуска: серия держится на отметках.",
    },
    {
        "key": "how.3",
        "description": "«Как работает бот», экран 3",
        "body": (
            "Частоту выбираешь сам: можно начать с 3 раз в неделю. Две недели получается — бот предложит увеличить частоту. "
            "Если получается выполнять цель уровня две недели подряд — это чек-поинт, задание усложнится. "
            "А если задание у тебя уже и так в привычке, нажми «Уже делаю это»: чтобы перейти дальше, хватит одной недели."
        ),
    },
    {
        "key": "how.4",
        "description": "«Как работает бот», экран 4",
        "body": "Не получается? Бот предложит снизить частоту или откатить сложность задания.",
    },
    {
        "key": "how.5",
        "description": "«Как работает бот», экран 5",
        "body": "За отметки — очки, серия 🔥, заморозки и достижения. Раз в неделю — итоги и бонусный мини-челлендж.",
    },
    {
        "key": "how.6",
        "description": "«Как работает бот», экран 6",
        "body": (
            "Почему так: привычка складывается из повторений одного и того же действия, в среднем за два месяца, "
            "и один пропуск её не ломает. Подробнее — в выпуске подкаста про привычки.\n\n"
            "Источники: <a href=\"https://doi.org/10.1002/ejsp.674\">Lally et al., 2010</a>, "
            "<a href=\"https://youtu.be/VpTu1Eit7UQ\">«Спорт и торт», выпуск 13</a>."
        ),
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
        "description": "Итог недели: мини-челлендж следующей недели. {week}, {text}",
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
        "body": "{emoji} {title}: сейчас уровень {position} из 8",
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
        "key": "progress.cb_card_gone",
        "description": "Алерт: карточка нового задания уже настроена или неактуальна",
        "body": "Это задание уже настроено.",
    },
    {
        "key": "progress.card_started_now",
        "description": "Итог карточки нового уровня: задание уже в чек-листе",
        "body": "Новое задание уже в чек-листе.",
    },
    {
        "key": "progress.card_started_next",
        "description": "Итог карточки нового уровня: задание появится со следующей недели",
        "body": "Новое задание появится в чек-листе со следующей недели.",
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
    ("mastery_nutrition", "Мастерство: питание", "Пройдены 6 основных уровней питания"),
    ("mastery_sleep", "Мастерство: сон", "Пройдены 6 основных уровней сна"),
    ("mastery_activity", "Мастерство: активность", "Пройдены 6 основных уровней активности"),
    ("stage_1", "Этап 1", "Завершён 4-недельный этап 1"),
    ("stage_2", "Этап 2", "Завершён 4-недельный этап 2"),
    ("stage_3", "Этап 3", "Завершён 4-недельный этап 3"),
    ("stage_4", "Этап 4", "Завершён 4-недельный этап 4"),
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
    ("menu.header", "Шапка экрана меню. {title}, {week}, {stage}, {stage_title}",
     "<b>{title}</b>\nНеделя {week} · этап {stage} «{stage_title}»"),
    ("menu.title.tasks", "Заголовок: Мои задания", "🎯 Мои задания"),
    ("menu.title.path", "Заголовок: Путь", "🗺 Путь"),
    ("menu.title.stats", "Заголовок: Статистика", "📊 Статистика"),
    ("menu.title.calendar", "Заголовок: Календарь. {month}", "📅 {month}"),
    ("menu.title.achievements", "Заголовок: Достижения", "🏆 Достижения"),
    ("menu.title.library", "Заголовок: Библиотека", "📚 Библиотека"),
    ("menu.title.goals", "Заголовок: Мои цели", "🎯 Мои цели"),
    ("menu.btn.back", "Кнопка «назад»", "← Назад"),
    ("menu.btn.refresh", "Кнопка обновления экрана заданий", "🔄 Обновить"),
    ("menu.btn.why", "Кнопка «Зачем это»", "Зачем это"),
    ("menu.btn.tips", "Кнопка «Советы» (карточка «Как»)", "Советы"),
    ("menu.btn.deep", "Кнопка «Глубже»", "Глубже"),
    ("menu.btn.prep", "Кнопка подготовительного шага", "Подготовительный шаг сделан · +20"),
    ("menu.btn.preps", "Вкладка подготовительных заданий", "🧰 Подготовительные задания"),
    ("menu.btn.tasks", "Кнопка возврата к моим заданиям", "← К моим заданиям"),
    ("menu.btn.path", "Кнопка возврата к пути", "← К пути"),
    ("menu.btn.weekly", "Кнопка «уже сделано» для недельного задания. {title}", "✅ {title} — уже сделано"),
    ("menu.btn.challenge", "Кнопка мини-челленджа (отметить выполненным)", "🎲 Мини-челлендж выполнен · +50"),
    ("menu.btn.challenge_done", "Мини-челлендж уже отмечен", "✅ Мини-челлендж выполнен"),
    ("menu.btn.setup", "Кнопка новой карточки уровня. {title}", "Настроить «{title}»"),
    ("menu.btn.calendar", "Кнопка календаря", "📅 Календарь"),
    ("menu.btn.stats", "Кнопка возврата к статистике", "← Статистика"),
    ("menu.btn.goals", "Кнопка «Мои цели» в настройках", "🎯 Мои цели"),
    ("menu.btn.goal_long", "Кнопка: изменить долгосрочную цель", "Изменить долгосрочную"),
    ("menu.btn.goal_short", "Кнопка: изменить краткосрочную цель", "Изменить краткосрочную"),
    ("menu.btn.settings", "Кнопка возврата в настройки", "← Настройки"),
    ("menu.prep_done", "Подготовительный шаг отмечен (toast)", "+20 очков за подготовку"),
    ("menu.unavailable", "Кнопка устарела (toast)", "Эта кнопка уже неактуальна"),
    ("tasks.empty", "Нет активных заданий", "Пока нет активных заданий. Новые появятся в чек-листе, как только они начнутся."),
    ("tasks.what", "Задание. {task}", "📝 {task}"),
    ("tasks.line", "Как задание выглядит в чек-листе. {line}", "✔️ В чек-листе: {line}"),
    ("tasks.freq_same", "Частота равна цели. {per_week}", "🔁 {per_week} в неделю"),
    ("tasks.freq_own", "Своя частота ниже цели. {per_week}, {target}", "🔁 {per_week} в неделю, цель уровня {target}"),
    ("tasks.week", "Прогресс недели. {done}, {target}", "📆 На этой неделе: {done} из {target}"),
    ("tasks.prep", "Подготовка. {step}", "🧰 Подготовка: {step}"),
    ("tasks.preps.counter", "Счётчик подготовки. {done}, {total}", "Выполнено: {done} из {total}"),
    ("tasks.preps.help", "Назначение подготовки",
     "Подготовку выполняют один раз. Она не заменяет ежедневный чек-лист."),
    ("tasks.preps.empty", "Нет подготовительных заданий", "Сейчас подготовительных заданий нет."),
    ("tasks.preps.item", "Карточка подготовки. {number}, {emoji}, {direction}, {title}, {step}, {status}",
     "<b>{number}. {emoji} {direction} · {title}</b>\nЧто сделать: {step}\n{status}"),
    ("tasks.preps.done", "Статус выполненной подготовки", "✅ Выполнено"),
    ("tasks.preps.todo", "Статус невыполненной подготовки", "⬜ Не выполнено"),
    ("tasks.preps.mark", "Кнопка отметки подготовки. {number}, {emoji}, {title}",
     "Отметить {number}. {emoji} {title} · +20"),
    ("tasks.cp_weeks", "До чек-поинта. {left}, {target}", "🚩 До чек-поинта: ещё {left} по {target}"),
    ("tasks.cp_accelerated", "Чек-поинт ускоренного пути", "🚩 Ускорение: нужна 1 успешная неделя"),
    ("tasks.cp_now", "Чек-поинт по итогам недели", "🚩 Чек-поинт: решится по итогам этой недели"),
    ("tasks.cp_raise", "Своя частота ниже цели. {per_week}, {target}",
     "🚩 Сначала дойти до цели: сейчас {per_week}, цель {target}"),
    ("tasks.cp_plan_b", "План Б", "🚩 На Плане Б чек-поинт не считается"),
    ("tasks.cp_passed", "Чек-поинт пройден", "🚩 Чек-поинт пройден ✅"),
    ("tasks.next", "Следующий уровень. {title}", "➡️ Дальше: «{title}»"),
    ("tasks.next_advanced", "Следующий — продвинутый. {title}", "➡️ Дальше (продвинутый): «{title}»"),
    ("tasks.next_unlock", "Продвинутые уровни", "➡️ Продвинутые уровни откроются после 6-го"),
    ("tasks.next_maintenance", "Последний уровень", "➡️ Дальше — режим поддержания"),
    ("tasks.maintenance", "Направление пройдено. {emoji}, {title}",
     "🏁 {emoji} {title}: направление пройдено, привычки проверяются раз в неделю"),
    ("tasks.pending", "Новая карточка ждёт настройки. {emoji}, {title}", "🆕 {emoji} Новое задание «{title}» ждёт настройки"),
    ("tasks.challenge", "Мини-челлендж недели. {text}", "🎲 <b>Мини-челлендж недели</b>\n{text}"),
    ("tasks.goals", "Цели недели. {goals}", "🎯 Цели недели: {goals}"),
    ("tasks.nearest", "Ближайший чек-поинт. {emoji}, {title}, {left}", "⏭ Ближайший чек-поинт: {emoji} {title}, ещё {left}"),
    ("tasks.habits", "Закреплённые привычки. {habits}", "📌 <b>Закреплено</b>\n{habits}"),
    ("tasks.habit_yes", "Проверка привычки: держится", "держится ✅"),
    ("tasks.habit_sometimes", "Проверка привычки: иногда", "иногда 🤏"),
    ("tasks.habit_no", "Проверка привычки: нет", "пока нет"),
    ("tasks.habit_none", "Проверок привычки ещё не было", "ещё не проверяли"),
    ("tasks.week_word", "Единица недель. {n}", "{n} нед."),
    ("tasks.cards_header", "Карточки задания. {emoji}, {title}", "<b>{emoji} {title}</b>"),
    ("path.level_done", "Пройденный уровень. {position}, {title}", "✅ {position}. {title}"),
    ("path.level_current", "Текущий уровень. {position}, {title}", "▶️ {position}. {title}"),
    ("path.level_pending", "Следующий уровень ждёт настройки. {position}, {title}", "▶️ {position}. {title} · ждёт настройки"),
    ("path.level_scheduled", "Уровень настроен и начнётся со следующей недели. {position}, {title}",
     "▶️ {position}. {title} · со следующей недели"),
    ("path.level_locked", "Закрытый уровень. {position}, {title}", "🔒 {position}. {title}"),
    ("path.advanced", "Пометка продвинутого уровня", "продвинутый"),
    ("path.direction", "Направление. {emoji}, {title}, {position}, {total}, {bar}",
     "<b>{emoji} {title}</b>: уровень {position} из {total} {bar}"),
    ("path.direction_done", "Направление пройдено. {emoji}, {title}, {total}, {bar}",
     "<b>{emoji} {title}</b>: все {total} уровней {bar} 🏁"),
    ("path.footer", "Подпись под путём", "Новые уровни открываются после чек-поинта."),
    ("stats.streak", "Серия. {streak}, {days}, {best}, {freezes}",
     "🔥 Серия: {streak} {days} · лучшая {best} · ❄️ заморозок: {freezes}"),
    ("stats.points", "Очки и статус. {points}, {status}", "⭐ {points} очков · статус «{status}»"),
    ("stats.next_status", "До следующего статуса. {left}, {status}", "До «{status}» осталось {left}"),
    ("stats.last_status", "Последний статус", "Это высший статус"),
    ("stats.fill_head", "Заполнение чек-листов", "<b>Заполнение чек-листов</b>"),
    ("stats.exec_head", "Выполнение за период. {days}", "<b>Выполнение, {days}</b>"),
    ("stats.window_line", "Окно. {label}, {part}, {whole}, {pct}", "{label}: {part} из {whole} ({pct}%)"),
    ("stats.window_label", "Подпись окна. {n}", "{n} дн."),
    ("stats.no_days", "Окно пусто", "пока нет закрытых дней"),
    ("stats.no_tasks", "Нет заданий в окне", "нет заданий в этом окне"),
    ("stats.levels_head", "Уровни", "<b>Уровни</b>"),
    ("stats.level_line", "Уровень направления. {emoji}, {title}, {position}, {total}, {bar}",
     "{emoji} {title}: уровень {position} из {total} {bar}"),
    ("stats.level_done", "Направление пройдено. {emoji}, {title}, {total}, {bar}",
     "{emoji} {title}: все {total} уровней {bar} 🏁"),
    ("stats.legend", "Легенда календаря",
     "🟩 всё выполнено · 🟨 часть · 🟦 заполнено без выполнений · ⬜ не отмечено · ❄️ заморозка · ⏳ день открыт · ▫️ нет чек-листа"),
    ("stats.calendar_total", "Итог месяца календаря. {summary}", "{summary}"),
    ("ach.points_head", "Очки за 7 дней. {total}", "<b>Очки за 7 дней: +{total}</b>"),
    ("ach.points_none", "Очков за 7 дней нет", "За 7 дней очков пока нет."),
    ("ach.got_head", "Полученные. {n}", "<b>Получено: {n}</b>"),
    ("ach.closed_head", "Закрытые. {n}", "<b>Ещё впереди: {n}</b>"),
    ("ach.got_line", "Полученное достижение. {icon}, {title}, {date}", "{icon} {title} · {date}"),
    ("ach.closed_line", "Закрытое достижение. {title}, {condition}", "🔒 {title} — {condition}"),
    ("ach.none_yet", "Нет полученных", "Пока нет ни одного. Первое придёт за первый заполненный день."),
    ("ach.reason.daily_done", "Причина очков", "за ежедневные задания"),
    ("ach.reason.weekly_done", "Причина очков", "за недельные задания"),
    ("ach.reason.checklist_filled", "Причина очков", "за заполнение чек-листов"),
    ("ach.reason.perfect_day", "Причина очков", "за идеальные дни"),
    ("ach.reason.week_goal", "Причина очков", "за цели недели"),
    ("ach.reason.prep_step", "Причина очков", "за подготовку"),
    ("ach.reason.challenge", "Причина очков", "за мини-челленджи"),
    ("ach.reason.checkpoint", "Причина очков", "за чек-поинты"),
    ("ach.reason.comeback", "Причина очков", "за возвращение"),
    ("lib.intro", "Библиотека: выбор темы", "Выбери тему: в каждой — карточки твоих уровней и материалы канала и подкаста."),
    ("lib.topic.nutrition", "Тема библиотеки", "🥦 Питание"),
    ("lib.topic.sleep", "Тема библиотеки", "😴 Сон"),
    ("lib.topic.activity", "Тема библиотеки", "🚶 Активность"),
    ("lib.topic.habits", "Тема библиотеки", "🧠 Привычки"),
    ("lib.topic_title", "Заголовок темы. {topic}, {page}, {pages}", "<b>{topic}</b>"),
    ("lib.levels_head", "Карточки уровней", "<b>Карточки уровней</b> — выбери кнопкой"),
    ("lib.items_head", "Материалы темы. {page}, {pages}", "<b>Материалы</b> · страница {page} из {pages}"),
    ("lib.empty", "В теме нет материалов", "Материалы по теме ещё не готовы."),
    ("lib.preparing_mark", "Пометка материала в списке", "⏳ "),
    ("lib.item_preparing", "Материал ещё не готов. {title}", "⏳ <b>{title}</b>\n\nМатериал ещё не готов."),
    ("lib.item_link", "Ссылка материала. {link} — готовая ссылка", "🔗 {link}"),
    ("lib.level_gone", "Карточка недоступна", "Эта карточка пока недоступна"),
    ("goals.screen", "Мои цели. {long}, {short}",
     "<b>🎯 Мои цели</b>\n\nДолгосрочная: {long}\n\nКраткосрочная: {short}"),
    ("goals.empty", "Цель не задана", "не задана"),
    ("goals.ask_long", "Вопрос о долгосрочной цели",
     "Напиши долгосрочную цель одним сообщением: чего хочешь добиться за полгода или год."),
    ("goals.ask_short", "Вопрос о краткосрочной цели",
     "Напиши краткосрочную цель одним сообщением: чего хочешь добиться в ближайшие недели."),
]

BOT_TEXTS.extend({"key": k, "description": d, "body": b} for k, d, b in MENU_TEXTS)
