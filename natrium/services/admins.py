"""Администраторы: хеширование паролей (scrypt из stdlib), создание, серверные сессии."""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from ipaddress import IPv6Network, ip_address
from math import ceil

from anyio import to_thread
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import AdminAuditEvent, AdminLoginLimit, AdminSession, AdminUser

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
MIN_PASSWORD_LENGTH = 10
DEFAULT_ADMIN_ROLE = "admin"


class AdminError(ValueError):
    pass


class Permission(StrEnum):
    STUDENTS_READ = "students.read"
    ACCESS_WRITE = "access.write"
    CATALOG_READ = "catalog.read"
    CATALOG_WRITE = "catalog.write"
    DEMO = "demo.manage"


_ROLE_PERMISSIONS = {
    DEFAULT_ADMIN_ROLE: frozenset({
        Permission.STUDENTS_READ, Permission.ACCESS_WRITE, Permission.CATALOG_READ,
        Permission.CATALOG_WRITE, Permission.DEMO,
    }),
    "support": frozenset({Permission.STUDENTS_READ}),
    "catalog_editor": frozenset({Permission.CATALOG_READ, Permission.CATALOG_WRITE}),
}
ADMIN_ROLES = tuple(_ROLE_PERMISSIONS)


def permissions_for(role: str) -> frozenset[Permission]:
    return _ROLE_PERMISSIONS.get(role, frozenset())


def record_change(
    session: AsyncSession, *, actor_id: int | None, action: str, object_key: int | str,
    now: datetime, user_id: int | None = None,
) -> None:
    session.add(AdminAuditEvent(
        actor_id=actor_id, action=action, object_key=str(object_key), created_at=now, user_id=user_id,
    ))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if algo != "scrypt":
            return False
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Хеш для выравнивания времени ответа, когда логин не найден.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def _validate(username: str, password: str) -> str:
    username = username.strip()
    if not 3 <= len(username) <= 64:
        raise AdminError("Логин: от 3 до 64 символов")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AdminError(f"Пароль: не короче {MIN_PASSWORD_LENGTH} символов")
    return username


async def admin_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(AdminUser)) or 0)


async def create_admin(
    session: AsyncSession, username: str, password: str, *, role: str = DEFAULT_ADMIN_ROLE,
) -> AdminUser:
    if role not in _ROLE_PERMISSIONS:
        raise AdminError("Неизвестная роль администратора")
    username = _validate(username, password)
    if await session.scalar(select(AdminUser.id).where(AdminUser.username == username)):
        raise AdminError(f"Администратор {username} уже существует")
    admin = AdminUser(username=username, password_hash=hash_password(password), role=role)
    session.add(admin)
    await session.flush()
    return admin


async def set_password(session: AsyncSession, username: str, password: str) -> AdminUser:
    username = _validate(username, password)
    admin = await session.scalar(select(AdminUser).where(AdminUser.username == username).with_for_update())
    if admin is None:
        raise AdminError(f"Администратор {username} не найден")
    admin.password_hash = hash_password(password)
    await session.execute(delete(AdminSession).where(AdminSession.admin_id == admin.id))
    return admin


async def bootstrap_admin(session: AsyncSession, username: str | None, password: str | None) -> AdminUser | None:
    """Создаёт первого админа из окружения, только если админов ещё нет."""
    if not username or not password:
        return None
    if await admin_count(session) > 0:
        return None
    return await create_admin(session, username, password)


async def authenticate(session: AsyncSession, username: str, password: str) -> AdminUser | None:
    admin = await session.scalar(select(AdminUser).where(AdminUser.username == username.strip()).with_for_update())
    valid = await to_thread.run_sync(verify_password, password, admin.password_hash if admin else _DUMMY_HASH)
    return admin if admin and admin.is_active and valid else None


@dataclass(frozen=True)
class LoginResult:
    admin: AdminUser | None = None
    retry_after: int | None = None


async def prune_login_limits(session: AsyncSession, now: datetime) -> None:
    expired = (
        select(AdminLoginLimit.key).where(AdminLoginLimit.expires_at <= now)
        .order_by(AdminLoginLimit.expires_at).limit(500).with_for_update(skip_locked=True)
    )
    await session.execute(delete(AdminLoginLimit).where(AdminLoginLimit.key.in_(expired)))


def _peer_network(peer: str) -> str:
    """Кто считается одним посетителем: у IPv6 ему принадлежит вся подсеть /64."""
    try:
        address = ip_address(peer)
    except ValueError:
        return peer
    if address.version == 6:
        if address.ipv4_mapped is None:
            return str(IPv6Network((int(address), 64), strict=False))
        address = address.ipv4_mapped
    return str(address)


async def try_login(
    session: AsyncSession, username: str, password: str, *, peer: str, now: datetime,
    max_failures: int, window: timedelta, max_account_failures: int = 50,
) -> LoginResult:
    # Счётчик логина заводится и для несуществующего, чтобы по ответу нельзя было узнать, есть ли такой.
    login_key, peer_key = f"login:{_token_hash(username.strip())}", f"peer:{_token_hash(_peer_network(peer))}"
    limits = {login_key: max_account_failures, peer_key: max_failures}
    keys = [login_key, peer_key]
    # Одинаковый порядок захвата для всех процессов. Блокировки держатся до записи результата.
    stmt = insert(AdminLoginLimit).values([
        {"key": key, "failures": 0, "expires_at": now + window} for key in keys
    ])
    rows = (await session.scalars(
        stmt.on_conflict_do_update(index_elements=[AdminLoginLimit.key], set_={"key": stmt.excluded.key})
        .returning(AdminLoginLimit)
    )).all()
    for row in rows:
        if row.expires_at <= now:
            row.failures = 0
            row.expires_at = now + window
    deadlines = [row.expires_at for row in rows if row.failures >= limits[row.key]]
    if deadlines:
        return LoginResult(retry_after=max(1, ceil((max(deadlines) - now).total_seconds())))

    admin = await authenticate(session, username, password)
    if admin is None:
        for row in rows:
            if not row.failures:
                row.expires_at = now + window
            row.failures += 1
    else:
        for row in rows:
            if row.key == login_key:
                row.failures = 0
    return LoginResult(admin=admin)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class SessionContext:
    admin: AdminUser
    csrf_token: str


async def open_session(session: AsyncSession, admin: AdminUser, *, now: datetime, ttl: timedelta) -> str:
    token = secrets.token_urlsafe(32)
    session.add(AdminSession(
        token_hash=_token_hash(token), admin_id=admin.id, csrf_token=secrets.token_urlsafe(32),
        created_at=now, expires_at=now + ttl,
    ))
    admin.last_login_at = now
    await session.execute(delete(AdminSession).where(AdminSession.expires_at <= now))
    await session.flush()
    return token


async def resolve_session(session: AsyncSession, token: str | None, *, now: datetime) -> SessionContext | None:
    if not token:
        return None
    row = (
        await session.execute(
            select(AdminSession, AdminUser)
            .join(AdminUser, AdminUser.id == AdminSession.admin_id)
            .where(AdminSession.token_hash == _token_hash(token), AdminSession.expires_at > now, AdminUser.is_active)
        )
    ).first()
    if row is None:
        return None
    return SessionContext(admin=row.AdminUser, csrf_token=row.AdminSession.csrf_token)


async def close_session(session: AsyncSession, token: str | None) -> None:
    if token:
        await session.execute(delete(AdminSession).where(AdminSession.token_hash == _token_hash(token)))
