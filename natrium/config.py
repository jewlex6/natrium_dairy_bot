"""Настройки приложения из переменных окружения и файла .env."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://natrium:natrium@localhost:5442/natrium"
    bot_token: SecretStr | None = None
    # Базовый адрес Bot API вместо api.telegram.org. Только для локальных прогонов с фейковым сервером
    # (tools/fake_telegram), например http://127.0.0.1:8081. В бою не задавать.
    telegram_api_base: str | None = None
    # Публичный HTTPS-адрес Telegram Mini App.
    diary_url: str = "https://natrium.ambalminiapp.com"
    # Совместимость API дневника и админки.
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-6-luna"
    openai_transcribe_model: str = "gpt-transcribe"
    diary_ai_daily_limit: int = Field(default=30, ge=1)
    nutrition_daily_enabled: bool = False

    admin_session_ttl_hours: int = Field(default=12, ge=1, le=24 * 30)
    admin_login_max_failures: int = Field(default=5, ge=1, le=100)  # с одного адреса
    admin_login_max_account_failures: int = Field(default=50, ge=1, le=1000)  # по одному логину с любых адресов
    admin_login_window_seconds: int = Field(default=900, ge=1, le=86400)
    admin_cookie_secure: bool = False
    bootstrap_admin_username: str | None = None
    bootstrap_admin_password: SecretStr | None = None

    # Кому сторож пишет в Telegram о сбоях: @username или числовой ID. Пусто — выключено.
    alert_telegram: str | None = None
    # Адрес проверки админки для сторожа; задаёт docker-compose.yml.
    admin_health_url: str | None = None
    # Необязательный внешний сервис, ждущий сигнал о здоровье бота. Содержит секрет; пусто — выключено.
    health_ping_url: SecretStr | None = None

    support_contact: str | None = None
    default_timezone: str = "Europe/Moscow"

    # Канал с постами для карточек «Глубже» (номер поста берётся из url https://t.me/<канал>/<номер>).
    content_channel: str = "@natriumcf"
    # Копировать посты канала в чат (copyMessage). Включают, когда бот стал администратором канала;
    # пока выключено, вместо копии уходит ссылка на пост.
    channel_copy_enabled: bool = False

    # Демо-окружение (этап 05–06): включает демо-панель в карточке ученика с пометкой «демо». Выключено по умолчанию.
    demo_mode: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
