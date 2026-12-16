# Mini App Натриума

Приложение привычек на React, TypeScript и Vite. Бот открывает его по `DIARY_URL`. Отметки чек-листа остаются в чате.

## Сборка и локальная разработка

Из каталога `miniapp/` с Node.js 22.13+ или 24+:

```sh
npm ci
npm test
npm run build
```

Результат — `miniapp/dist`. Собирайте статику из той же версии, что бот и API. Для изолированного QA можно собрать `npm run build -- --outDir dist-habits` и задать `NATRIUM_DIARY_DIST=./miniapp/dist-habits` в отдельном проекте Compose. [Порядок запуска](../development-plan/RUNBOOK.md)

`npm run dev` проксирует `/api/habits` на `127.0.0.1:5175`. Откройте `/?fixture=home` для синтетического экрана без API, `/?fixture=Legacy` для универсальных карточек, `/?fixture=loading` или `/?fixture=error-503` для проверки состояний. Vite читает [фикстуры редизайна](../docs/design/redesign/fixtures/) и запасной каталог `miniapp/dev-fixtures`. Режим фикстур работает только в Vite dev.

## Маршруты и API

- `GET /` и `HEAD /` обслуживают HTML, `/assets/*` — ресурсы сборки, `GET /healthz` — ответ HTTP-сервиса.
- `GET /api/habits?page=…&target=…` возвращает `Screen`. По умолчанию `page=home`. Разделы — `home`, `tasks`, `path`, `stats`, `achievements`, `library`, `settings`, `onboarding`. Параметр `target` открывает подраздел.
- `POST /api/habits` принимает JSON с `action` и необязательным строковым `value` и возвращает следующий экран. Используйте токены последнего ответа. При конфликте перечитайте экран.
- Оба метода требуют `Authorization: tma …` с исходной строкой `Telegram.WebApp.initData`. Сервер проверяет подпись, время запуска (до часа), отзыв сессии и период доступа. Статика и API работают на одном origin.
- `401` требует заново открыть приложение из Telegram, `403` означает закрытый доступ, `409` — устаревшее действие, `422` — ошибка ввода. Обычная вкладка без данных запуска предлагает открыть приложение из Telegram.

[Контракт редизайна](../docs/design/miniapp-redesign.md) · [Проверка в Telegram](../docs/pilot/acceptance.md)
