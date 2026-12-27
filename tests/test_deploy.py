"""Настройки установки: доверенный прокси админки и deploy/backup.sh. Docker подменён, база и сеть не нужны."""

import fcntl
import hashlib
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

ROOT = Path(__file__).resolve().parent.parent


def trusted_by_default() -> str:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    value = compose["services"]["admin"]["environment"]["FORWARDED_ALLOW_IPS"]
    return re.fullmatch(r"\$\{FORWARDED_ALLOW_IPS:-(.+)\}", value)[1]


async def client_seen(peer: str, forwarded: str) -> str:
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["client"][0])

    scope = {"type": "http", "client": (peer, 40000), "headers": [(b"x-forwarded-for", forwarded.encode())]}
    await ProxyHeadersMiddleware(app, trusted_hosts=trusted_by_default())(scope, None, None)
    return seen[0]


@pytest.mark.parametrize("gateway", ["172.18.0.1", "192.168.80.1"])
async def test_docker_gateway_is_trusted_and_forged_address_is_ignored(gateway):
    # Левый адрес посетитель вписал сам, правый добавил nginx.
    assert await client_seen(gateway, "198.51.100.7, 203.0.113.5") == "203.0.113.5"


async def test_untrusted_peer_cannot_name_itself():
    assert trusted_by_default() != "*"
    assert await client_seen("203.0.113.9", "198.51.100.7") == "203.0.113.9"


FAKE_DOCKER = """#!/usr/bin/env bash
# docker compose exec -T <служба> <команда> …
shift 4
case $1 in
    pg_dump)
        [ "$FAKE" = dumpfail ] && { printf 'HEAD data END'; exit 1; }
        [ "$FAKE" = cut ] && { printf 'HEAD data'; exit 0; }
        printf 'HEAD data END' ;;
    pg_restore)
        data=$(cat)
        # «Состарить» свежую копию: так видно, что её не удаляют и при странном времени файла.
        [ "$FAKE" = aged ] && touch -d '40 days ago' "$BACKUP_DIR"/.natrium-*.dump.partial
        # Оглавление (--list) читается и у обрезанного файла, всё содержимое — нет.
        [ "$2" = --list ] || [[ $data == *END ]] ;;
    psql) printf '%s\\n' "$*" >>"$MARKS" ;;
esac
"""

PREVIOUS = "natrium-2020-01-01-033000.dump"


class Backup:
    def __init__(self, root: Path) -> None:
        self.dir, self.marks = root / "backups", root / "marks"
        self.dir.mkdir()
        docker = root / "bin" / "docker"
        docker.parent.mkdir()
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        self.env = {
            "PATH": f"{docker.parent}:{os.environ['PATH']}", "PROJECT_DIR": str(root),
            "BACKUP_DIR": str(self.dir), "MARKS": str(self.marks),
        }
        self.old(PREVIOUS, "previous")

    def old(self, name: str, text: str = "x") -> None:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        os.utime(path, (time.time() - 40 * 86400,) * 2)

    def run(self, fake: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(ROOT / "deploy" / "backup.sh")], env=self.env | {"FAKE": fake},
            capture_output=True, text=True, timeout=5, umask=0o022,
        )

    def files(self) -> set[str]:
        return {path.name for path in self.dir.iterdir()} - {".lock"}

    def assert_failed(self, result: subprocess.CompletedProcess, *also: str) -> None:
        assert result.returncode != 0 and "backup:" in result.stderr
        assert self.files() == {PREVIOUS, *also}
        assert (self.dir / PREVIOUS).read_text() == "previous"
        assert not self.marks.exists()


@pytest.fixture
def backup(tmp_path):
    return Backup(tmp_path)


def test_backup_is_private_checksummed_and_marked(backup):
    result = backup.run()
    assert result.returncode == 0, result.stderr
    [name] = [n for n in backup.files() if n.endswith(".dump")]
    assert re.fullmatch(r"natrium-\d{4}-\d{2}-\d{2}-\d{6}\.dump", name)
    assert backup.files() == {name, f"{name}.sha256"}
    for path in (backup.dir / name, backup.dir / f"{name}.sha256"):
        assert path.stat().st_mode & 0o777 == 0o600
    digest = hashlib.sha256((backup.dir / name).read_bytes()).hexdigest()
    assert (backup.dir / f"{name}.sha256").read_text() == f"{digest}  {name}\n"
    assert "INSERT INTO service_state (id, last_backup_at)" in backup.marks.read_text()


@pytest.mark.parametrize("fake", ["cut", "dumpfail"])
def test_failed_backup_changes_nothing(backup, fake):
    backup.assert_failed(backup.run(fake))


def test_second_backup_does_not_touch_the_running_one(backup):
    running = ".natrium-2020-01-02-033000.dump.partial"
    backup.old(running)
    with (backup.dir / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        backup.assert_failed(backup.run(), running)


def test_leftover_of_a_crashed_run_is_removed(backup):
    backup.old(".natrium-2020-01-02-033000.dump.partial")
    assert backup.run().returncode == 0
    assert not any(name.endswith(".partial") for name in backup.files())


def test_pruning_keeps_the_new_copy_and_foreign_files(backup):
    foreign = {"natrium-manual.dump", f"{PREVIOUS}.bak", "notes.txt"}
    for name in foreign | {f"{PREVIOUS}.sha256"}:
        backup.old(name)
    result = backup.run("aged")
    assert result.returncode == 0, result.stderr
    [new] = [n for n in backup.files() - foreign if n.endswith(".dump")]
    assert new != PREVIOUS
    assert backup.files() == foreign | {new, f"{new}.sha256"}
