"""Экспорт сбросов и допуск к запуску после изолированного восстановления."""

import argparse
import asyncio
import hashlib
import json
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from natrium.db import make_engine, make_session_factory
from natrium.models import TelegramUser
from natrium.models.users import DeletionEvent, DeletionLogState
from natrium.services.delete_data import reset_profile
from natrium.services.users import get_profile


class RecoveryError(RuntimeError):
    """Условия безопасного восстановления не выполнены."""


def _encode(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _private_directory(path: Path) -> None:
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RecoveryError("Каталог восстановления должен принадлежать оператору и иметь режим 0700")


def _read(path: Path) -> dict:
    _private_directory(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RecoveryError("Файл восстановления должен принадлежать оператору и иметь режим 0600")
        raw = file.read()
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and _encode(value) == raw:
            return value
    except (ValueError, RecursionError):
        pass
    raise RecoveryError("Некорректный формат файла восстановления")


def _write(path: Path, value: dict, *, replace: bool = False) -> None:
    _private_directory(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(_encode(value))
            file.flush()
            os.fsync(file.fileno())
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
                temp.unlink()
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


def _uuid(value: str) -> UUID:
    parsed = UUID(value)
    if value != str(parsed) or parsed.version != 4:
        raise ValueError
    return parsed


@dataclass(frozen=True)
class Event:
    position: int
    event_id: UUID
    owner_id: UUID
    generation: int
    occurred_at: datetime

    def encode(self) -> dict:
        return {
            "position": self.position, "event_id": str(self.event_id), "owner_id": str(self.owner_id),
            "generation": self.generation, "occurred_at": self.occurred_at.astimezone(UTC).isoformat(),
        }

    @classmethod
    def decode(cls, data: dict) -> "Event":
        event = cls(
            data["position"], _uuid(data["event_id"]), _uuid(data["owner_id"]),
            data["generation"], datetime.fromisoformat(data["occurred_at"]),
        )
        if (
            type(event.position) is not int or type(event.generation) is not int
            or event.occurred_at.tzinfo is None or event.encode() != data
        ):
            raise ValueError
        return event


def _chain(contour: UUID, events: list[Event]) -> tuple[list[str], dict[UUID, int]]:
    previous = hashlib.sha256(b"natrium/deletion-log/v1/" + contour.bytes).digest()
    hashes = [previous.hex()]
    generations: dict[UUID, int] = {}
    event_ids: set[UUID] = set()
    for position, event in enumerate(events, 1):
        if (
            event.position != position or event.event_id in event_ids
            or event.generation != generations.get(event.owner_id, 0)
        ):
            raise RecoveryError("Нарушены порядок, уникальность или поколения журнала сбросов")
        event_ids.add(event.event_id)
        generations[event.owner_id] = event.generation + 1
        previous = hashlib.sha256(previous + _encode(event.encode())).digest()
        hashes.append(previous.hex())
    return hashes, generations


async def _load_log(session: AsyncSession) -> tuple[DeletionLogState, list[Event], list[str]]:
    # Под этой же блокировкой рабочее удаление присваивает следующую позицию.
    state = await session.get(DeletionLogState, 1, with_for_update=True)
    if state is None:
        raise RecoveryError("В копии отсутствует состояние журнала сбросов")
    rows = await session.scalars(select(DeletionEvent).order_by(DeletionEvent.position))
    events = [Event(r.position, r.event_id, r.owner_id, r.generation, r.occurred_at) for r in rows]
    if state.position != len(events):
        raise RecoveryError("Позиция БД расходится с журналом сбросов")
    hashes, generations = _chain(state.contour_id, events)
    owners = await session.execute(select(TelegramUser.recovery_id, TelegramUser.profile_generation))
    if any(generation != generations.get(owner, 0) for owner, generation in owners):
        raise RecoveryError("Поколения профилей расходятся с журналом сбросов")
    return state, events, hashes


def _registry(path: Path, contour: UUID) -> list[Event]:
    data = _read(path)
    try:
        if (
            data.keys() != {"format", "contour", "events"} or data["format"] != "natrium-registry-v1"
            or _uuid(data["contour"]) != contour or not isinstance(data["events"], list)
        ):
            raise ValueError
        return [Event.decode(event) for event in data["events"]]
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise RecoveryError("Реестр сбросов повреждён или относится к другому контуру") from None


def _nonce(path: Path) -> UUID:
    data = _read(path)
    try:
        if data.keys() != {"format", "nonce"} or data["format"] != "natrium-restore-v1":
            raise ValueError
        return _uuid(data["nonce"])
    except (AttributeError, TypeError, ValueError):
        raise RecoveryError("Некорректный запрос на восстановление") from None


def begin_restore(request: Path) -> None:
    _write(request, {"format": "natrium-restore-v1", "nonce": str(uuid4())})


async def export_registry(engine: AsyncEngine, registry: Path) -> int:
    async with make_session_factory(engine).begin() as session:
        state, events, _ = await _load_log(session)
        try:
            existing = _registry(registry, state.contour_id)
            replace = True
        except FileNotFoundError:
            existing, replace = [], False
        if len(existing) < state.exported_position or existing != events[:len(existing)]:
            raise RecoveryError("Внешний реестр отстал, опережает БД или содержит конфликт")
        if not replace or existing != events:
            _write(registry, {
                "format": "natrium-registry-v1", "contour": str(state.contour_id),
                "events": [event.encode() for event in events],
            }, replace=replace)
        state.exported_position = state.position
        return state.position


async def attest_source(engine: AsyncEngine, request: Path, witness: Path) -> int:
    """Запускать доверенным оператором на исходном контуре после остановки всех записей."""
    nonce = _nonce(request)
    async with make_session_factory(engine).begin() as session:
        state, _, hashes = await _load_log(session)
        evidence = {
            "format": "natrium-source-v1", "contour": str(state.contour_id), "nonce": str(nonce),
            "position": state.position, "digest": hashes[-1],
        }
        try:
            _write(witness, evidence)
        except FileExistsError:
            if _read(witness) != evidence:
                raise RecoveryError("Для запроса уже существует другое свидетельство") from None
        return state.position


@dataclass(frozen=True)
class RestoreFiles:
    request: Path
    witness: Path
    registry: Path

    @classmethod
    def from_env(cls) -> "RestoreFiles":
        try:
            paths = [Path(os.environ[f"NATRIUM_RESTORE_{name}"]) for name in ("REQUEST", "WITNESS", "REGISTRY")]
        except KeyError:
            raise RecoveryError("Требуются пути запроса, свидетельства и реестра восстановления") from None
        if not all(path.is_absolute() for path in paths):
            raise RecoveryError("Пути восстановления должны быть абсолютными")
        return cls(*paths)


def _verified_registry(
    files: RestoreFiles, state: DeletionLogState,
) -> tuple[UUID, int, str, list[Event]]:
    nonce = _nonce(files.request)
    evidence = _read(files.witness)
    registry = _registry(files.registry, state.contour_id)
    hashes, _ = _chain(state.contour_id, registry)
    position = evidence.get("position")
    if (
        evidence.keys() != {"format", "contour", "nonce", "position", "digest"}
        or evidence["format"] != "natrium-source-v1" or evidence["nonce"] != str(nonce)
        or evidence["contour"] != str(state.contour_id) or type(position) is not int
        or not 0 <= position <= len(registry) or evidence["digest"] != hashes[position]
    ):
        raise RecoveryError("Реестр не подтверждён свидетельством источника для текущего восстановления")
    return nonce, position, hashes[position], registry


def _check_receipt(
    state: DeletionLogState, events: list[Event], nonce: UUID, position: int, digest: str, registry: list[Event],
) -> None:
    if (
        state.reconciled_nonce != nonce or state.reconciled_digest != digest
        or len(registry) < max(position, state.exported_position) or registry != events[:len(registry)]
    ):
        raise RecoveryError("Сверка текущего восстановления не подтверждена в БД")


async def assert_reconciled(engine: AsyncEngine) -> None:
    files = RestoreFiles.from_env()
    async with make_session_factory(engine).begin() as session:
        state, events, _ = await _load_log(session)
        _check_receipt(state, events, *_verified_registry(files, state))


async def reconcile_restore(engine: AsyncEngine, files: RestoreFiles, *, default_timezone: str) -> int:
    try:
        ZoneInfo(default_timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise RecoveryError("Некорректный часовой пояс для сброса профиля") from None
    async with make_session_factory(engine).begin() as session:
        state, events, _ = await _load_log(session)
        nonce, position, digest, registry = _verified_registry(files, state)
        if state.reconciled_nonce == nonce:
            _check_receipt(state, events, nonce, position, digest, registry)
            return 0
        if len(registry) != position or events != registry[:len(events)]:
            raise RecoveryError("Реестр не заканчивается на срезе источника или копия не совпадает с его префиксом")

        now = datetime.now(UTC)
        for event in registry[len(events):]:
            user = await session.scalar(
                select(TelegramUser).where(TelegramUser.recovery_id == event.owner_id).with_for_update()
            )
            if user is not None:
                if user.profile_generation != event.generation:
                    raise RecoveryError("Поколение владельца расходится с воспроизводимым событием")
                await reset_profile(
                    session, user, await get_profile(session, user.id, lock=True),
                    revoked_at=max(now, event.occurred_at), default_timezone=default_timezone,
                )
            session.add(DeletionEvent(
                position=event.position, event_id=event.event_id, owner_id=event.owner_id,
                generation=event.generation, occurred_at=event.occurred_at,
            ))
        state.position = state.exported_position = position
        state.reconciled_nonce = nonce
        state.reconciled_digest = digest
        return position - len(events)


async def _run(args: argparse.Namespace) -> int:
    engine = make_engine(os.environ["DATABASE_URL"], hide_parameters=True)
    try:
        if args.command == "export":
            return await export_registry(engine, args.registry)
        if args.command == "attest":
            return await attest_source(engine, args.request, args.witness)
        if args.command == "reconcile":
            return await reconcile_restore(engine, RestoreFiles.from_env(), default_timezone=args.default_timezone)
        await assert_reconciled(engine)
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("begin").add_argument("request", type=Path)
    commands.add_parser("export").add_argument("registry", type=Path)
    attest = commands.add_parser("attest")
    attest.add_argument("request", type=Path)
    attest.add_argument("witness", type=Path)
    attest.add_argument("--source-frozen", action="store_true", required=True)
    commands.add_parser("reconcile").add_argument("--default-timezone", required=True)
    commands.add_parser("check")
    args = parser.parse_args(argv)
    try:
        if args.command == "begin":
            begin_restore(args.request)
        else:
            print(asyncio.run(_run(args)))
    except RecoveryError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, SQLAlchemyError, ValueError, KeyError):
        print("Не удалось прочитать или записать данные восстановления", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
