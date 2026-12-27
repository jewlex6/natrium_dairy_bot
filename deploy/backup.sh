#!/usr/bin/env bash
# Ежедневная копия базы: cron → этот скрипт. Настройки и проверка восстановления — docs/deploy/server.md.
# Время удачной копии пишется в базу: если его не обновляли 26 часов, об этом напишет сторож.
set -euo pipefail
umask 077

PROJECT_DIR=${PROJECT_DIR:-/opt/natrium}
BACKUP_DIR=${BACKUP_DIR:-/opt/natrium-backups}
PG_SERVICE=${PG_SERVICE:-postgres}
PG_USER=${PG_USER:-natrium}
PG_DB=${PG_DB:-natrium}
KEEP_DAYS=${KEEP_DAYS:-14}

fail() {
    echo "backup: $(date '+%F %T') $1" >&2
    exit 1
}

# Ввод закрывается явно там, где он не нужен: exec -T иначе читает чужой stdin.
in_postgres() { docker compose exec -T "$PG_SERVICE" "$@"; }

[[ $KEEP_DAYS =~ ^[0-9]+$ ]] || fail "KEEP_DAYS должно быть числом дней"
cd "$PROJECT_DIR" || fail "нет каталога проекта $PROJECT_DIR"
mkdir -p "$BACKUP_DIR" || fail "не создаётся каталог копий $BACKUP_DIR"
exec 9>"$BACKUP_DIR/.lock" || fail "нет записи в $BACKUP_DIR"
flock -n 9 || fail "копия уже делается другим запуском"
# Замок наш, значит недописанные файлы остались от прежних сбоев.
rm -f "$BACKUP_DIR"/.natrium-*.partial

name=natrium-$(date +%F-%H%M%S).dump
tmp=$BACKUP_DIR/.$name.partial
sum_tmp=$BACKUP_DIR/.$name.sha256.partial
trap 'rm -f "$tmp" "$sum_tmp"' EXIT

in_postgres pg_dump -U "$PG_USER" -Fc "$PG_DB" </dev/null >"$tmp" \
    || fail "pg_dump не сделал копию (база запущена? хватает ли места?)"
# pg_restore --list читает только оглавление и обрезанный файл пропускает, поэтому читаем всё.
in_postgres pg_restore -f /dev/null <"$tmp" || fail "копия не читается до конца, не сохранена"
sum=$(sha256sum <"$tmp") || fail "не считается контрольная сумма"
printf '%s  %s\n' "${sum%% *}" "$name" >"$sum_tmp" || fail "не пишется контрольная сумма"
sync "$tmp" "$sum_tmp" || fail "копия не записалась на диск"
mv "$sum_tmp" "$BACKUP_DIR/$name.sha256" || fail "не переименовывается контрольная сумма"
mv "$tmp" "$BACKUP_DIR/$name" || fail "не переименовывается копия"

# Только свои файлы и только после новой удачной копии; она сама не удаляется.
find "$BACKUP_DIR" -maxdepth 1 -type f -regextype posix-extended \
    -regex '.*/natrium-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}\.dump' -mtime +"$KEEP_DAYS" ! -name "$name" -print0 |
    while IFS= read -r -d '' old; do
        rm -f "$old" "$old.sha256"
    done || fail "копия $name сделана, но старые не удаляются"

in_postgres psql -U "$PG_USER" -d "$PG_DB" -qv ON_ERROR_STOP=1 -c "SET lock_timeout = '30s';
    INSERT INTO service_state (id, last_backup_at) VALUES (1, now())
    ON CONFLICT (id) DO UPDATE SET last_backup_at = excluded.last_backup_at" </dev/null >/dev/null \
    || fail "копия $name сделана, но отметка для сторожа не записалась (схема базы 0036 или новее?)"
echo "backup: $(date '+%F %T') готово: $BACKUP_DIR/$name"
