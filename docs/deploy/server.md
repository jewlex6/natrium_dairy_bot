# Развёртывание на сервере клиента (REG.RU)

Инструкция для установки рабочего бота, Mini App и админки на VPS клиента. Стек запускается через Docker Compose из [`docker-compose.yml`](../../docker-compose.yml): Postgres, разовый шаг миграций, бот (long polling), API дневника с Mini App и админка. Порядок обновления и отката описан в [RUNBOOK](../../development-plan/RUNBOOK.md).

## 1. Что запросить у клиента

### Сервер

- Облачный VPS/VDS в REG.RU. Виртуальный хостинг не подходит, нужен Docker.
- ОС: Ubuntu 24.04 LTS (или 22.04).
- Ресурсы: минимум 2 vCPU, 2 ГБ RAM, 30 ГБ SSD. Комфортно 4 ГБ RAM.
- Публичный IPv4.
- SSH-доступ: отдельный пользователь с `sudo` и вход по ключу. Передайте клиенту свой публичный ключ (`~/.ssh/id_ed25519.pub`). Пароль root не нужен.
- Подключённое резервное копирование или снапшоты сервера в панели REG.RU, либо согласие клиента их включить.

### Домен

- Поддомен для Mini App, например `app.example.ru`, с A-записью на IP сервера. Telegram открывает Mini App только по HTTPS.
- Поддомен для админки, например `admin.example.ru`, с A-записью на тот же IP.
- Либо доступ к DNS-зоне, либо клиент добавляет записи сам.

### Telegram и данные для `.env`

- Токен боевого бота от @BotFather (`BOT_TOKEN`).
- Канал с постами (`CONTENT_CHANNEL`). Для копирования постов бот добавляется в канал администратором.
- Контакт поддержки (`SUPPORT_CONTACT`).
- Логин первого администратора админки. Пароль задаёте вы и передаёте клиенту отдельно.
- Ключ OpenAI (`OPENAI_API_KEY`) и дневной бюджет, если нужен AI в дневнике. См. раздел 10.

## 2. Подготовка сервера

```bash
ssh user@IP

sudo apt update && sudo apt -y upgrade
sudo timedatectl set-timezone Europe/Moscow

# Файрвол: наружу только SSH и веб. Порты Compose слушают 127.0.0.1.
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable

# Swap, если RAM 2 ГБ
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Отключите вход по паролю: в `/etc/ssh/sshd_config` задайте `PasswordAuthentication no`, затем `sudo systemctl restart ssh`. Проверьте вход по ключу в отдельной сессии до закрытия текущей.

## 3. Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # перелогиньтесь после этого
docker compose version
```

Docker Hub может быть недоступен или ограничен с российских IP. Если `docker pull postgres:16.16-alpine3.24` падает, добавьте зеркало в `/etc/docker/daemon.json`:

```json
{
  "registry-mirrors": ["https://mirror.gcr.io"]
}
```

```bash
sudo systemctl restart docker
```

Образ Postgres закреплён по digest, поэтому зеркало должно отдавать тот же образ. Подмена образа приведёт к ошибке pull, а не к тихой замене.

## 4. Код и сборка Mini App

Код кладётся в `/opt/natrium`.

**Вариант А — git.** Для приватного репозитория создайте на сервере ключ (`ssh-keygen -t ed25519`) и добавьте его в репозиторий как deploy key только на чтение.

```bash
sudo mkdir -p /opt/natrium && sudo chown $USER: /opt/natrium
git clone git@github.com:OWNER/REPO.git /opt/natrium
```

**Вариант Б — копирование с вашей машины.**

```bash
rsync -az --delete \
  --exclude .git --exclude .env --exclude node_modules --exclude .venv \
  ./ user@IP:/opt/natrium/
```

**Сборка Mini App.** Node на сервер ставить не обязательно. Соберите статику локально из той же версии кода и скопируйте:

```bash
npm --prefix miniapp ci
npm --prefix miniapp run build
rsync -az --delete miniapp/dist/ user@IP:/opt/natrium/miniapp/dist/
```

Без каталога `miniapp/dist` контейнер `diary` не запустится: bind mount создан с `create_host_path: false`.

## 5. Файл `.env`

```bash
cd /opt/natrium
cp .env.example .env
chmod 600 .env
```

Рабочие значения:

```ini
BOT_TOKEN=<токен боевого бота>
DIARY_URL=https://app.example.ru

POSTGRES_PASSWORD=<длинный случайный пароль>   # openssl rand -hex 24
# DATABASE_URL внутри Compose подставляется автоматически из POSTGRES_PASSWORD.

ADMIN_COOKIE_SECURE=true
BOOTSTRAP_ADMIN_USERNAME=<логин>
BOOTSTRAP_ADMIN_PASSWORD=<пароль от 10 символов>

SUPPORT_CONTACT=@<поддержка>
CONTENT_CHANNEL=@<канал>
CHANNEL_COPY_ENABLED=false     # true после добавления бота админом канала

DEMO_MODE=false
DEFAULT_TIMEZONE=Europe/Moscow

ALERT_TELEGRAM=@<кому писать о сбоях>   # см. раздел 9

# OPENAI_API_KEY=...           # см. раздел 10
```

Не задавайте `TELEGRAM_API_BASE`: он нужен только для локальных прогонов. `POSTGRES_PASSWORD` задаётся до первого запуска. После создания тома `pgdata` смена переменной пароль в базе не меняет.

## 6. Запуск

```bash
cd /opt/natrium
docker compose up -d --build
docker compose ps
docker compose logs -f bot
```

Шаг `migrate` выполняет `natrium migrate --seed` и завершается с кодом 0. После него поднимаются `bot`, `diary`, `admin` и `watch` ([оповещения о сбоях](#9-оповещение-о-сбоях)). Проверка каталога:

```bash
docker compose exec admin natrium check
```

После первого входа в админку уберите `BOOTSTRAP_ADMIN_*` из `.env` и выполните `docker compose up -d`. Дополнительные учётные записи создаются командой `docker compose exec admin natrium create-admin --username NAME --role ROLE`.

Бот работает в единственном экземпляре. Не масштабируйте сервис `bot` и не запускайте тот же токен на другом сервере (в том числе на стенде разработчика): два poller'а конфликтуют.

## 7. Nginx и HTTPS

```bash
sudo apt -y install nginx certbot python3-certbot-nginx
```

`/etc/nginx/sites-available/natrium`:

```nginx
server {
    listen 80;
    server_name app.example.ru;

    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:5175;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

server {
    listen 80;
    server_name admin.example.ru;

    # Желательно ограничить доступ IP-адресами клиента:
    # allow 203.0.113.10;
    # deny all;

    location / {
        proxy_pass http://127.0.0.1:8010;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/natrium /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx

sudo certbot --nginx -d app.example.ru -d admin.example.ru
```

Certbot сам добавит редирект на HTTPS и таймер продления. Проверка продления: `sudo certbot renew --dry-run`.

## 8. Проверка после запуска

1. `https://app.example.ru` открывается с валидным сертификатом.
2. `https://admin.example.ru` показывает форму входа, вход работает.
3. Боту в Telegram уходит `/start`, он отвечает.
4. Кнопка дневника в боте открывает Mini App, данные загружаются.
5. `docker compose logs bot --since 10m` без ошибок. Работает один poller и фоновый цикл `checklists` (см. [операции](../pilot/operations.md)).
6. Перезагрузка `sudo reboot`: после неё все контейнеры поднимаются сами (`restart: unless-stopped`).

## 9. Оповещение о сбоях

О сбоях пишет сам бот: в чат приходит сообщение «❗️ ВАЖНО» с причиной и временем начала, а после восстановления — «✅ Бот снова работает» с длительностью. Отправляет их отдельная служба `watch` от имени того же бота, поэтому сообщение придёт, даже если процесс бота упал.

1. Получатель нажимает `/start` в боте. Без этого Telegram не разрешит боту писать первым.
2. Впишите его в `.env`: `ALERT_TELEGRAM=@username` (или числовой Telegram ID) и выполните `docker compose up -d watch`.
3. Отправьте пробное сообщение. В нём видно, открываются ли Mini App и админка с сервера:

    ```bash
    docker compose run --rm watch natrium-watch --test
    ```

4. Пробный сбой: `docker compose stop bot`, через 10–12 минут придёт сообщение, затем `docker compose start bot`.

| Что случилось | Когда придёт сообщение |
|---|---|
| Бот остановлен, база не отвечает, рассылка чек-листов падает | через 10–12 минут |
| Не открывается Mini App (`DIARY_URL`) или админка | через 10–12 минут |
| Не отвечает Telegram | когда Telegram вернётся |
| Перезагружался весь сервер | после включения, если простой был дольше 5 минут |
| Бот не работал от 5 до 10 минут | после восстановления |

Если сервер выключен целиком, сообщить об этом некому: `watch` работает на нём же. Необязательное дополнение — внешний сервис, который ждёт регулярный сигнал и сам поднимает тревогу. Адрес проверки задаётся в `HEALTH_PING_URL`, бот обращается к нему не чаще раза в минуту и только после исправного прохода. Адрес секретный.

Рассылка, которая идёт дольше 10 минут, тоже вызовет сообщение: снаружи она не отличается от зависания.

Что делает Docker: контейнер с непройденной проверкой виден в `docker compose ps` как `unhealthy`, но сам из-за этого не перезапускается. Бот становится `unhealthy` и на время недоступности Telegram, после восстановления статус вернётся сам. Зависший проход планировщика завершает процесс через 15 минут (если заблокирован весь процесс — через 17), и Docker поднимает его снова.

Простои дольше 5 минут записываются в базу:

```bash
docker compose exec postgres psql -U natrium natrium \
  -c "SELECT started_at, ended_at, reason FROM service_outages ORDER BY started_at DESC LIMIT 20"
```

Время в UTC, пустой `ended_at` — простой ещё идёт. Причины: `bot` — процесс не работал или перезапускался, в том числе из-за недоступной базы; `telegram` — Telegram не отвечал; `scheduler` — проход планировщика падал или завис. Подробности — в `docker compose logs bot`: там тип ошибки, файл, строка и функция.

## 10. Ограничения российского сервера

- **Telegram API.** Бот сам опрашивает `api.telegram.org`, входящие соединения от Telegram не нужны. При замедлении Telegram в РФ ответы бота могут задерживаться. Проверка доступа: `curl -sS https://api.telegram.org` должен вернуть ответ, а не таймаут.
- **OpenAI.** OpenAI отклоняет запросы с российских IP. Адрес `https://api.openai.com` зашит в `natrium/services/diary_ai.py`, настройки прокси нет. На этом сервере AI в дневнике работать не будет, пока в код не добавлена поддержка `OPENAI_BASE_URL` или прокси. До этого `OPENAI_API_KEY` не задавайте.
- **Персональные данные.** Хранение базы в РФ соответствует 152-ФЗ. Отправка текстов дневника в OpenAI — трансграничная передача, её нужно согласовать с клиентом.

## 11. Резервные копии

Скрипт `/opt/natrium/backup.sh`:

```bash
#!/usr/bin/env bash
set -euo pipefail
cd /opt/natrium
mkdir -p /opt/natrium-backups
f=/opt/natrium-backups/natrium-$(date +%F-%H%M).dump
docker compose exec -T postgres pg_dump -U natrium -Fc natrium > "$f"
chmod 600 "$f"
sha256sum "$f" > "$f.sha256"
find /opt/natrium-backups -name 'natrium-*' -mtime +14 -delete
```

```bash
chmod +x /opt/natrium/backup.sh
( crontab -l 2>/dev/null; echo '30 3 * * * /opt/natrium/backup.sh' ) | crontab -
```

Дампы содержат персональные данные. Храните их с ограниченными правами и копируйте вне сервера (например, в S3-хранилище REG.RU). Срок хранения и восстановление — по [порядку восстановления](../pilot/recovery.md), включая сверку удалений перед подключением восстановленной базы.

## 12. Обновление

```bash
cd /opt/natrium
./backup.sh
git pull                      # или rsync с вашей машины
# пересоберите miniapp/dist из той же версии и скопируйте на сервер
docker compose up -d --build
docker compose logs -f migrate bot
```

Статика Mini App и backend обновляются вместе. Подробности и откат — в [RUNBOOK](../../development-plan/RUNBOOK.md).

## Полезные команды

| Задача | Команда |
|---|---|
| Состояние | `docker compose ps` |
| Логи бота | `docker compose logs -f --tail 200 bot` |
| Перезапуск сервиса | `docker compose restart bot` |
| Остановить всё | `docker compose down` (данные в томе `pgdata` сохраняются) |
| Консоль базы | `docker compose exec postgres psql -U natrium natrium` |
| Простои бота | `docker compose exec postgres psql -U natrium natrium -c "SELECT * FROM service_outages ORDER BY started_at DESC LIMIT 20"` |
| Место на диске | `df -h` и `docker system df` |
