"""Страж демо-сервиса: управление «временем» доступно только в демо-окружении и только для учеников с меткой «демо»."""

from natrium.config import Settings
from natrium.models import TelegramUser


class DemoError(Exception):
    """Базовая ошибка демо-сервиса; текст понятен администратору и показывается как уведомление."""


class DemoDisabled(DemoError):
    """Демо-окружение выключено (DEMO_MODE не включён)."""


class DemoNotAllowed(DemoError):
    """Ученик не помечен как «демо»: его данные демо-сервис менять не вправе."""


def ensure_demo(settings: Settings, user: TelegramUser) -> None:
    if not settings.demo_mode:
        raise DemoDisabled("Демо-окружение выключено: задайте DEMO_MODE=true.")
    if not user.is_demo:
        raise DemoNotAllowed("Ученик не помечен как «демо»: демо-действия для него запрещены.")
