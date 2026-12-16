"""Общие условия допуска сервиса к работе."""

import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from natrium.config import get_settings
from natrium.models import TelegramUser


class ServiceNotReady(RuntimeError):
    """Диагностика, которую можно вывести в журнал запуска."""


async def assert_service_ready(engine: AsyncEngine) -> None:
    try:
        if not get_settings().demo_mode:
            async with engine.connect() as connection:
                has_demo_users = await connection.scalar(
                    select(select(TelegramUser.id).where(TelegramUser.is_demo.is_(True)).exists())
                )
            if has_demo_users:
                raise ServiceNotReady("В рабочей базе есть демо-профили")
    except ServiceNotReady:
        raise
    except Exception:
        raise ServiceNotReady("Не удалось проверить демо-профили и конфигурацию") from None

    if os.environ.get("NATRIUM_RESTORE_REQUIRED") == "1":
        try:
            from natrium.services.recovery import assert_reconciled

            await assert_reconciled(engine)
        except Exception:
            raise ServiceNotReady("Не подтверждена сверка восстановления базы") from None
