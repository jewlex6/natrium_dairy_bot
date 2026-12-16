"""Проверка формата ссылок каталога без сетевых запросов."""

import re
from urllib.parse import SplitResult, urlsplit

BAD_URL_CHARS = re.compile(r"""[\s\x00-\x1f\x7f-\x9f\\<>"`]""")
HOST_LABEL = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")
POST_PATH = re.compile(r"/([A-Za-z0-9_]+)/([1-9][0-9]{0,9})/?")
CHANNEL_HANDLE = re.compile(r"@[A-Za-z0-9_]+")
MAX_POST_ID = 2**31 - 1


def _post_ref(parts: SplitResult) -> tuple[str, int] | None:
    if parts.scheme != "https" or parts.netloc.lower() != "t.me":
        return None
    match = POST_PATH.fullmatch(parts.path)
    if not match or (message_id := int(match[2])) > MAX_POST_ID:
        return None
    return match[1], message_id


def _valid_host(host: str, netloc: str) -> bool:
    if netloc.startswith("["):
        # urlsplit уже проверил IPv6; после скобки допустим только порт.
        suffix = netloc.partition("]")[2]
        return not suffix or bool(re.fullmatch(r":[0-9]+", suffix))
    if netloc.endswith(":"):
        return False
    domain = host.encode("idna").decode("ascii").removesuffix(".")
    return len(domain) <= 253 and all(HOST_LABEL.fullmatch(label) for label in domain.split("."))


def validate_url(raw: str | None, *, source_type: str | None = None) -> str | None:
    """Пустая строка даёт None, ошибочный адрес даёт ValueError для редактора."""
    url = (raw or "").strip()
    if not url:
        return None
    if len(url) > 2000:
        raise ValueError("Ссылка длиннее 2000 символов")
    if BAD_URL_CHARS.search(url):
        raise ValueError("В ссылке не должно быть пробелов и служебных символов")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
        valid_host = host is not None and _valid_host(host, parts.netloc)
    except ValueError as exc:
        raise ValueError("В ссылке указан некорректный адрес сайта") from exc
    if (parts.scheme not in ("http", "https") or not valid_host or port == 0
            or "@" in parts.netloc or "%" in parts.netloc):
        raise ValueError("Ссылка должна начинаться с http:// или https:// и содержать адрес сайта")
    if source_type == "telegram_post" and _post_ref(parts) is None:
        raise ValueError("Для поста Telegram нужна ссылка вида https://t.me/канал/123")
    return url


def post_ref(url: str | None) -> tuple[str, int] | None:
    """Имя канала и номер поста из публичной HTTPS-ссылки Telegram."""
    try:
        checked = validate_url(url)
    except ValueError:
        return None
    return _post_ref(urlsplit(checked)) if checked else None


def approved_post(chat: str, *, copy_enabled: bool, channel: str) -> bool:
    """CHANNEL_COPY_ENABLED подтверждает разрешение клиента для CONTENT_CHANNEL."""
    return bool(copy_enabled and CHANNEL_HANDLE.fullmatch(chat) and chat.lower() == channel.strip().lower())
