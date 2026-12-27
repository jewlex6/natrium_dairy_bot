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
  --exclude .git --exclude .env --exclude node_modules --exclude .venv --exclude backups \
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
# Считаются только отправки формы входа: у остальных запросов ключ пустой, и они не ограничиваются.
map $request_method $natrium_login_key {
    default "";
    POST    $binary_remote_addr;
}
limit_req_zone $natrium_login_key zone=natrium_login:10m rate=10r/m;

server {
    listen 80;
    server_name app.example.ru;

    client_max_body_size 20m;

    # HSTS: браузер год открывает этот адрес только по HTTPS. По HTTP заголовок ни на что не влияет.
    add_header Strict-Transport-Security "max-age=31536000" always;

    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;

    location / {
        proxy_pass http://127.0.0.1:5175;
    }
}

server {
    listen 80;
    server_name admin.example.ru;

    add_header Strict-Transport-Security "max-age=31536000" always;

    # Вход в админку только с адресов клиента. Подходит, если у всех администраторов постоянный адрес
    # (офис, свой VPN). С мобильным интернетом и домашним динамическим адресом не подходит.
    # allow 203.0.113.10;
    # deny all;

    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;

    # Не больше 10 попыток входа в минуту с одного адреса; сама страница входа открывается без ограничения.
    location = /login {
        limit_req zone=natrium_login burst=5 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8010;
    }

    location / {
        proxy_pass http://127.0.0.1:8010;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/natrium /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx

sudo certbot --nginx -d app.example.ru -d admin.example.ru
```

Certbot сам допишет в эти блоки `listen 443 ssl` и сертификаты, добавит редирект на HTTPS и таймер продления. Проверка продления: `sudo certbot renew --dry-run`.

Про настройки, которые легко сломать при правке:

- HSTS стоит в тех же блоках `server`, куда certbot дописывает 443. Если добавить свой `add_header` внутрь `location`, nginx перестанет отдавать там все заголовки уровнем выше: повторите в этом `location` и HSTS. С `proxy_set_header` то же самое.
- `includeSubDomains` и `preload` не добавляйте: домен принадлежит клиенту, на других поддоменах могут быть сайты без HTTPS, а отменить это быстро нельзя.

Проверьте после certbot:

```bash
curl -sSI https://app.example.ru/healthz | grep -i strict-transport
curl -sSI https://admin.example.ru/login | grep -i strict-transport
```

### Адрес посетителя и лимит входа

Админка сама блокирует вход на 15 минут после пяти неверных паролей с одного адреса. За nginx настоящий адрес приходит в `X-Forwarded-For`, и админка верит этому заголовку только от доверенных адресов: в `docker-compose.yml` это `FORWARDED_ALLOW_IPS`, по умолчанию `172.16.0.0/12,192.168.0.0/16` — сети, которые раздаёт Docker. Менять нужно, только если Docker на сервере настроен на другие диапазоны: задайте переменную в `.env`. Значение `*` не ставьте: тогда любой посетитель подделает свой адрес. Если администраторы заходят из тех же частных диапазонов (локальная сеть, VPN), сузьте значение до подсети проекта: `docker network inspect natrium_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'`.

Проверка: пять раз войдите с телефона по мобильному интернету с выдуманным логином, затем под своим с компьютера в другой сети. Второй вход должен пройти.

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
| Резервная копия не делалась больше 26 часов | сразу, как это заметит `watch`; после новой копии — «✅ Резервная копия снова сделана» |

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

Копию делает [`deploy/backup.sh`](../../deploy/backup.sh): дамп пишется во временный файл, читается целиком через `pg_restore` и только после этого получает имя `natrium-ДАТА-ВРЕМЯ.dump`, рядом кладётся `.sha256`. Копии старше 14 дней удаляются после новой удачной. Другие файлы в каталоге скрипт не трогает.

```bash
sudo install -d -m 700 -o "$USER" -g "$USER" /opt/natrium-backups
/opt/natrium/deploy/backup.sh && ls -l /opt/natrium-backups
( crontab -l 2>/dev/null; echo '30 3 * * * /opt/natrium/deploy/backup.sh >> /opt/natrium-backups/backup.log 2>&1' ) | crontab -
```

Первый запуск сделайте руками, как выше: пока не было ни одной удачной копии, `watch` о копиях молчит. Дальше, если новой копии нет 26 часов (ошибка, переполненный диск, остановленная база или не запустившийся cron), он напишет об этом. Причина — в `backup.log`.

Настройки задаются переменными окружения, в crontab — перед именем скрипта:

| Переменная | По умолчанию | Что это |
|---|---|---|
| `PROJECT_DIR` | `/opt/natrium` | каталог с Compose-файлом и `.env` |
| `BACKUP_DIR` | `/opt/natrium-backups` | куда класть копии; не внутри каталога, который обновляется `rsync --delete` |
| `PG_SERVICE` | `postgres` | служба PostgreSQL в Compose (на общем сервере `habits-postgres`) |
| `PG_DB`, `PG_USER` | `natrium` | база и пользователь |
| `KEEP_DAYS` | `14` | сколько дней хранить |

Дампы содержат персональные данные. Храните их с ограниченными правами и копируйте вне сервера (например, в S3-хранилище REG.RU). Срок хранения и восстановление — по [порядку восстановления](../pilot/recovery.md), включая сверку удалений перед подключением восстановленной базы.

### Пробное восстановление

Раз в месяц и после установки проверяйте, что свежая копия разворачивается. Она восстанавливается в отдельную базу `natrium_restore_check` того же контейнера, приложение к ней не подключается, рабочая база не меняется. Нужно свободное место не меньше размера базы.

```bash
cd /opt/natrium
f=$(ls -1 /opt/natrium-backups/natrium-[0-9]*.dump | tail -n 1); echo "$f"
(cd /opt/natrium-backups && sha256sum -c "$(basename "$f").sha256")
docker compose exec -T postgres createdb -U natrium natrium_restore_check
docker compose exec -T postgres pg_restore -U natrium -d natrium_restore_check --exit-on-error < "$f"
```

Если `createdb` сообщил, что база уже есть, она осталась от прошлой проверки: удалите её последней командой раздела и начните заново. Сравните число строк и версию схемы в копии и в рабочей базе:

```bash
for db in natrium natrium_restore_check; do
  echo "== $db"
  docker compose exec -T postgres psql -U natrium -d "$db" -At -F ' ' -c "
    SELECT 'alembic', version_num FROM alembic_version
    UNION ALL SELECT 'telegram_users', count(*)::text FROM telegram_users
    UNION ALL SELECT 'user_profiles', count(*)::text FROM user_profiles
    UNION ALL SELECT 'checklists', count(*)::text FROM checklists
    UNION ALL SELECT 'points_ledger', count(*)::text FROM points_ledger
    UNION ALL SELECT 'food_journal_entries', count(*)::text FROM food_journal_entries
    UNION ALL SELECT 'bot_texts', count(*)::text FROM bot_texts
    UNION ALL SELECT 'admin_users', count(*)::text FROM admin_users"
done
```

Версия `alembic` должна совпадать, число строк — тоже или чуть меньше в копии: в рабочую базу пишут и после копирования. Затем удалите пробную базу. Имя в команде должно быть именно таким:

```bash
docker compose exec -T postgres dropdb -U natrium natrium_restore_check
```

## 12. Обновление

На время перезапуска бот, Mini App и админка недоступны: обычно около минуты (на стенде 46 секунд), на слабом сервере или с долгой миграцией — несколько минут. Нажатия и сообщения ученики не теряют: Telegram отдаст их боту после запуска. Соберите образ заранее, пока всё работает, а `watch` остановите первым, чтобы он не сообщил о плановой остановке.

```bash
cd /opt/natrium
./deploy/backup.sh            # при первом обновлении с этим скриптом — прежней командой копирования
git pull                      # или rsync с вашей машины
docker compose build
docker compose stop watch
docker compose stop bot diary admin
# скопируйте miniapp/dist, собранный из той же версии
docker compose up -d
docker compose ps
docker compose logs --tail 50 migrate bot
```

`up -d` сам применяет миграции и снова запускает `watch`. Если обновление застряло, `watch` стоит и о сбое не напишет: запустите его командой `docker compose up -d watch` или проверьте бота сами.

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
