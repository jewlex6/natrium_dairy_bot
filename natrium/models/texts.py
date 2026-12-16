"""Тексты бота, редактируемые из админки."""

from typing import Any

from sqlalchemy import String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base, TimestampMixin


class BotText(TimestampMixin, Base):
    """Шаблон сообщения. body — HTML-разметка Telegram, плейсхолдеры в формате {name}."""

    __tablename__ = "bot_texts"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
