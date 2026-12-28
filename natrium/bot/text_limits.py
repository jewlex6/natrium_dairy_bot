"""Лимиты Telegram на длину текста: он считается в UTF-16, а не в символах Python."""


def utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def clip(value: str, limit: int) -> str:
    """Обрезка по лимиту Telegram."""
    if utf16_len(value) <= limit:
        return value
    value = value[:max(limit - 1, 0)]
    while value and utf16_len(value) > limit - 1:
        value = value[:-1]
    return value.rstrip() + "…"
