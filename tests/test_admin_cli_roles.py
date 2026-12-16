import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from natrium import cli
from natrium.models import AdminSession, AdminUser
from natrium.services.admins import AdminError, create_admin, open_session, verify_password


PASSWORD_VAR = "NATRIUM_TEST_ADMIN_ROLE_PASSWORD"
PASSWORD = "synthetic-old-password"


@pytest.fixture
def create_command(settings, monkeypatch):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setenv(PASSWORD_VAR, PASSWORD)
    return ["create-admin", "--username", "synthetic-operator", "--password-env", PASSWORD_VAR]


@pytest.mark.parametrize("role", [None, "admin", "support", "catalog_editor", "ai_observer"])
async def test_create_admin_cli_persists_selected_role(create_command, session_factory, role):
    flags = ["--role", role] if role is not None else []
    assert await asyncio.to_thread(cli.main, [*create_command, *flags]) == 0
    async with session_factory() as session:
        admin = (await session.scalars(select(AdminUser))).one()
        assert admin.role == (role or "admin")
        assert verify_password(PASSWORD, admin.password_hash)


@pytest.mark.parametrize("role", ["admin", "support", "future_role"])
def test_invalid_cli_role_combinations_fail_before_password(role, monkeypatch, capsys):
    def unexpected_password_read(_):
        pytest.fail("CLI прочитал пароль до проверки аргументов")

    monkeypatch.setattr(cli, "_read_password", unexpected_password_read)
    args = ["create-admin", "--username", "synthetic-operator", "--role", role]
    if role != "future_role":
        args.append("--reset-password")
    with pytest.raises(SystemExit) as error:
        cli.main(args)
    assert error.value.code == 2
    assert "--role" in capsys.readouterr().err


async def test_reset_password_keeps_existing_role_and_revokes_sessions(
    create_command, session_factory, clock, monkeypatch,
):
    assert await asyncio.to_thread(cli.main, [*create_command, "--role", "catalog_editor"]) == 0
    async with session_factory.begin() as session:
        admin = (await session.scalars(select(AdminUser))).one()
        await open_session(session, admin, now=clock.now(), ttl=timedelta(hours=1))
    new_password = "synthetic-new-password"
    monkeypatch.setenv(PASSWORD_VAR, new_password)
    assert await asyncio.to_thread(cli.main, [*create_command, "--reset-password"]) == 0
    async with session_factory() as session:
        admin = (await session.scalars(select(AdminUser))).one()
        assert admin.role == "catalog_editor"
        assert verify_password(new_password, admin.password_hash)
        assert not verify_password(PASSWORD, admin.password_hash)
        assert await session.scalar(select(AdminSession.token_hash)) is None


async def test_create_admin_applies_role_on_first_flush_and_rejects_unknown_role(session_factory):
    async with session_factory() as session:
        with pytest.raises(AdminError, match="Неизвестная роль"):
            await create_admin(session, "synthetic-invalid", PASSWORD, role="future_role")
        assert await session.scalar(select(AdminUser.id)) is None
        admin = await create_admin(session, "synthetic-support", PASSWORD, role="support")
        assert await session.scalar(select(AdminUser.role).where(AdminUser.id == admin.id)) == "support"
        await session.rollback()
