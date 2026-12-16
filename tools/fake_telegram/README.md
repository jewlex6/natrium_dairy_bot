# Фейковый Telegram Bot API

> ⚠️ **Только для локальной проверки.** Сервер без авторизации, всё состояние в памяти. В бою
> `TELEGRAM_API_BASE` не задавать, к настоящему Telegram сервер отношения не имеет.

## Зачем

Прогнать настоящие процессы (`natrium-bot` с планировщиком, `natrium-admin`) сквозным сценарием без
реального аккаунта Telegram: скрипт «пишет» от имени пользователя, «нажимает» кнопки, читает чат бота и
замеряет, когда сообщение появилось. Новых зависимостей нет (aiohttp ставится вместе с aiogram, httpx — в dev).

## Запуск

```bash
# 1. Сервер (из корня репозитория)
.venv/bin/python -m tools.fake_telegram.server --port 8081 [--state-dir DIR]

# 2. Бот против него (база — отдельная, не рабочая!)
TELEGRAM_API_BASE=http://127.0.0.1:8081 BOT_TOKEN=123:fake \
  DATABASE_URL=postgresql+asyncpg://natrium:natrium@localhost:5442/natrium_fake_smoke natrium-bot
```

`--state-dir` — куда складывать картинки из `sendPhoto` (по умолчанию временный каталог, путь пишется в лог
при старте и отдаётся в `photo_path` чата). Адрес по умолчанию `127.0.0.1`.

## Клиент (CLI)

Адрес сервера: `--url` или `FAKE_TELEGRAM_URL` (по умолчанию `http://127.0.0.1:8081`).

```bash
.venv/bin/python -m tools.fake_telegram.client text 777 /start --first-name Аня
.venv/bin/python -m tools.fake_telegram.client wait 777 "Добро пожаловать" --timeout 20
.venv/bin/python -m tools.fake_telegram.client chat 777              # [--since N] [--all] [--json]
.venv/bin/python -m tools.fake_telegram.client press 777 --button "Сделано"
.venv/bin/python -m tools.fake_telegram.client press 777 --message-id 5 --data "task:done:3"
.venv/bin/python -m tools.fake_telegram.client log [--since N]
.venv/bin/python -m tools.fake_telegram.client reset
```

## Клиент (Python)

```python
from tools.fake_telegram.client import FakeTelegramClient

c = FakeTelegramClient("http://127.0.0.1:8081")
cur = c.cursor(777)                       # позиция чата: ждать только новое
c.send_text(777, "/start")
m = c.wait_for(777, "Добро пожаловать", timeout=20, since=cur)   # опрос раз в 0.5 с
print(m["text"], m["buttons"], m["found_after"])                  # found_after — секунды ожидания
c.press(777, button_text=m["buttons"][0][0]["text"])
```

`wait_for` принимает подстроку (ищет в тексте/подписи и в тексте кнопок) или функцию от dict сообщения.
Для замера времени показа есть поля `ts` (создано), `edited_ts` (последняя правка) — unix-время сервера.

## Управляющий API (`/_control`)

| Запрос | Что делает |
|---|---|
| `POST /users/{id}/text` `{"text", "first_name"?, "username"?}` | сообщение от пользователя (`/cmd` → entity `bot_command`) |
| `POST /users/{id}/press` `{"message_id", "data"}` или `{"button_text", "message_id"?}` | callback_query с актуальным сообщением и клавиатурой; ответ — `callback_data` |
| `GET /users/{id}/chat?since=<rev>[&all=1]` | сообщения бота с учётом правок и удалений; `since` фильтрует по `rev` (номер последнего изменения), `cursor` — текущий rev |
| `GET /log?since=<seq>` | сырой лог вызовов Bot API со временем |
| `POST /reset` | очистить чаты, очередь и лог |

Сообщение в чате: `seq` (порядок создания), `rev`, `message_id`, `text` (для HTML теги вырезаны), `raw`
(как отправлено), `buttons` (ряды `{"text", "callback_data"|"url"}`), `photo_path`, `deleted`, `edit_count`,
`history` (прежние версии), `ts`, `edited_ts`. В ответе чата ещё `callback_answers` (ответы на `answerCallbackQuery`).

## Поддержанные методы Bot API

`getMe`, `deleteWebhook`, `setMyCommands`, `getUpdates` (long polling: `offset`, `limit`, `timeout`,
`allowed_updates`), `sendMessage`, `editMessageText`, `editMessageReplyMarkup`, `editMessageCaption`,
`deleteMessage`, `answerCallbackQuery`, `sendPhoto` (multipart, картинка сохраняется в state-dir), `copyMessage`
(в чате появляется текст `[копия поста <канал>/<id>]`). Любой другой метод отвечает `{"ok": true, "result": true}`
и пишется в лог. Токен в пути любой. Принимаются JSON, form-urlencoded и multipart.

## Ограничения

- Только личные чаты (`chat_id` = `user_id`); группы, каналы, inline-режим, вебхуки не эмулируются.
- Лимиты и форматирование Telegram не проверяются; HTML лишь вырезается в обычный текст.
- Правка с тем же текстом и клавиатурой даёт ошибку «message is not modified», как в настоящем Telegram.
- `reset` не откатывает `update_id` (бот помнит свой offset).
- Ответ на callback не показывается пользователю как всплывашка, только пишется в `callback_answers`.
