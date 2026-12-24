"""Кнопки перехода в разделы Mini App из личного чата."""

from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, WebAppInfo

Page = Literal["home", "tasks", "settings", "stats", "path", "achievements", "library", "onboarding", "diary"]

LABELS: dict[Page, str] = {
    "home": "Открыть Натриум",
    "tasks": "🎯 Мои задания",
    "settings": "⚙️ Настройки",
    "stats": "📊 Статистика",
    "path": "🗺 Путь",
    "achievements": "🏆 Достижения",
    "library": "📚 Библиотека",
    "onboarding": "Настроить программу",
    "diary": "🍽 Дневник питания",
}


def web_app(base_url: str, page: Page) -> WebAppInfo:
    parts = urlsplit(base_url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "page"]
    return WebAppInfo(url=parts._replace(query=urlencode([*query, ("page", page)])).geturl())


def page_keyboard(base_url: str, page: Page, *, label: str | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label or LABELS[page], web_app=web_app(base_url, page)),
    ]])


def with_task_links(
    markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None, base_url: str,
) -> InlineKeyboardMarkup | ReplyKeyboardMarkup | None:
    """Переводит кнопки сохранённых карточек прогрессии при отправке из очереди."""
    if not isinstance(markup, InlineKeyboardMarkup):
        return markup
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=button.text, web_app=web_app(base_url, "tasks"))
            if (button.callback_data or "").startswith("pc:") else button
            for button in row
        ]
        for row in markup.inline_keyboard
    ])
