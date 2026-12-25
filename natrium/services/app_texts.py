"""Подписи Mini App с правками из bot_texts. Подстановки без HTML-экранирования: React экранирует сам."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import BotText
from natrium.seed.app_texts import CLIENT_KEYS, DEFAULTS, PLACEHOLDER_RE


def plural_form(n: int) -> int:
    """Номер формы русского слова: 1 день, 2 дня, 5 дней."""
    last, last2 = abs(n) % 10, abs(n) % 100
    if last == 1 and last2 != 11:
        return 0
    return 1 if 2 <= last <= 4 and not 12 <= last2 <= 14 else 2


def fill(template: str, values: dict[str, object]) -> str:
    # Замена по одной подстановке: лишняя скобка из базы остаётся текстом и не роняет экран.
    return PLACEHOLDER_RE.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], template)


class Labels:
    def __init__(self, overrides: dict[str, str] | None = None):
        self.overrides = overrides or {}

    def _body(self, key: str) -> str:
        default = DEFAULTS[key]  # неизвестный ключ — опечатка в коде
        return self.overrides.get(key, default)

    def __call__(self, key: str, **values: object) -> str:
        return fill(self._body(key), values)

    def plural(self, key: str, n: int, **values: object) -> str:
        forms = self._body(key).split("|")
        if len(forms) != 3:
            forms = DEFAULTS[key].split("|")
        return fill(forms[plural_form(n)], {"n": n, **values})

    def client(self) -> dict[str, str]:
        """Клиентские подписи, отличающиеся от заводских."""
        return {k: v for k, v in self.overrides.items() if k in CLIENT_KEYS and v != DEFAULTS[k]}

    def translate(self, message: str) -> str:
        """Готовый текст ошибки, равный заводскому, заменяется правкой из базы."""
        return next((
            body for key, body in self.overrides.items()
            if key.startswith("app.error.") and DEFAULTS.get(key) == message
        ), message)


DEFAULT_LABELS = Labels()


async def load_labels(session: AsyncSession) -> Labels:
    rows = await session.execute(select(BotText.key, BotText.body).where(BotText.key.startswith("app.")))
    return Labels({key: body for key, body in rows if key in DEFAULTS and body != DEFAULTS[key]})
