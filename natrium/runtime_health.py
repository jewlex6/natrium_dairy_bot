"""Heartbeat фоновых задач и локальная проверка: python -m natrium.runtime_health."""

import argparse
import json
import math
import os
import stat
import time
from contextvars import ContextVar
from pathlib import Path
from tempfile import NamedTemporaryFile

JOB_NAMES = ("checklists",)
tick_failed = ContextVar("tick_failed", default=False)


def record_tick_error() -> None:
    """Отмечает перехваченную ошибку в текущем тике, не прерывая остальные операции."""
    tick_failed.set(True)


def heartbeat_directory() -> Path:
    default = Path("/tmp") / f"natrium-heartbeat-{os.getuid()}"
    return Path(os.environ.get("NATRIUM_HEARTBEAT_DIR", str(default)))


class Heartbeat:
    def __init__(self, directory: Path):
        self.directory = directory
        self.last_success: dict[str, float] = {}

    def write(self, name: str, status: str) -> None:
        now = time.time()
        if status == "ok":
            self.last_success[name] = now
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError("Небезопасный каталог heartbeat")
        path = self.directory / f"{name}.json"
        with NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump({"status": status, "last_success": self.last_success.get(name)}, handle)
                handle.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)


def job_status(directory: Path, name: str, max_age: float, now: float) -> str:
    try:
        with (directory / f"{name}.json").open() as handle:
            value = json.load(handle)
        status = value["status"]
        if status in ("starting", "stopped", "error"):
            return status
        stamp = value["last_success"]
        if status != "ok" or type(stamp) not in (int, float) or not 0 < stamp <= now:
            return "invalid"
        return "stale" if now - stamp > max_age else "ok"
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError, KeyError, TypeError):
        return "invalid"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=heartbeat_directory())
    parser.add_argument("--max-age", type=float, default=120, help="Порог свежести в секундах")
    args = parser.parse_args(argv)
    if not math.isfinite(args.max_age) or args.max_age <= 0:
        parser.error("--max-age должен быть положительным конечным числом")
    now = time.time()
    statuses = {name: job_status(args.directory, name, args.max_age, now) for name in JOB_NAMES}
    for name, status in statuses.items():
        print(f"{name} {status}")
    return int(any(status != "ok" for status in statuses.values()))


if __name__ == "__main__":
    raise SystemExit(main())
