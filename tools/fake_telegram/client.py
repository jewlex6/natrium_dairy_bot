"""Клиент управляющего API фейкового Telegram: для сценарных скриптов и командной строки.

    from tools.fake_telegram.client import FakeTelegramClient
    c = FakeTelegramClient()
    c.send_text(777, "/start")
    msg = c.wait_for(777, "Добро пожаловать", timeout=15)
    c.press(777, button_text="Сделано")

CLI: `.venv/bin/python -m tools.fake_telegram.client chat 777` (см. README.md).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Callable

import httpx

DEFAULT_URL = os.environ.get("FAKE_TELEGRAM_URL", "http://127.0.0.1:8081")

Predicate = str | Callable[[dict], bool]


class FakeTelegramError(RuntimeError):
    pass


class FakeTelegramClient:
    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 10.0):
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "FakeTelegramClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _call(self, method: str, url: str, **kw) -> dict:
        r = self._http.request(method, url, **kw)
        try:
            body = r.json()
        except ValueError:
            raise FakeTelegramError(f"{r.status_code}: {r.text}") from None
        if r.status_code >= 400 or not body.get("ok", False):
            raise FakeTelegramError(body.get("error") or body.get("description") or str(body))
        return body

    def send_text(self, user_id: int, text: str, first_name: str | None = None, username: str | None = None) -> dict:
        """Сообщение от пользователя боту. `/команда` уходит с entity bot_command."""
        payload = {"text": text}
        if first_name:
            payload["first_name"] = first_name
        if username:
            payload["username"] = username
        return self._call("POST", f"/_control/users/{user_id}/text", json=payload)

    def press(self, user_id: int, data: str | None = None, button_text: str | None = None,
              message_id: int | None = None) -> dict:
        """Нажать кнопку: по callback_data (+message_id) или по тексту (в последнем сообщении, где она есть)."""
        payload: dict = {}
        if data is not None:
            payload["data"] = data
        if button_text is not None:
            payload["button_text"] = button_text
        if message_id is not None:
            payload["message_id"] = message_id
        return self._call("POST", f"/_control/users/{user_id}/press", json=payload)

    def chat(self, user_id: int, since: int = 0, include_user: bool = False) -> dict:
        """Состояние чата: `{"cursor", "messages": [...], "callback_answers": [...]}`."""
        params = {"since": since}
        if include_user:
            params["all"] = 1
        return self._call("GET", f"/_control/users/{user_id}/chat", params=params)

    def log(self, since: int = 0) -> dict:
        return self._call("GET", "/_control/log", params={"since": since})

    def reset(self) -> None:
        self._call("POST", "/_control/reset")

    def cursor(self, user_id: int) -> int:
        """Текущая позиция чата: передай в wait_for(since=...), чтобы ждать только новое."""
        return self.chat(user_id, since=10**12)["cursor"]

    def wait_for(self, user_id: int, predicate: Predicate, timeout: float = 30.0,
                 since: int | None = None, poll: float = 0.5, include_deleted: bool = False) -> dict:
        """Ждёт сообщение бота (новое или изменённое после `since`), подходящее под предикат.

        predicate: подстрока текста/подписи/кнопок или функция от dict сообщения. По умолчанию
        since = текущая позиция чата на момент вызова, то есть ждём только новое.
        Возвращает сообщение (с полем `found_after` — секунды ожидания). По таймауту — TimeoutError.
        """
        if isinstance(predicate, str):
            needle = predicate

            def check(m: dict) -> bool:
                buttons = " ".join(b.get("text", "") for row in m["buttons"] for b in row)
                return needle in m["text"] or needle in buttons
        else:
            check = predicate
        if since is None:
            since = self.cursor(user_id)
        start = time.monotonic()
        deadline = start + timeout
        while True:
            for m in self.chat(user_id, since=since)["messages"]:
                if (include_deleted or not m["deleted"]) and check(m):
                    m["found_after"] = time.monotonic() - start
                    return m
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Сообщение не появилось за {timeout} с (пользователь {user_id})")
            time.sleep(poll)


# --- CLI --------------------------------------------------------------------------
def _fmt_message(m: dict) -> str:
    flags = []
    if m["deleted"]:
        flags.append("удалено")
    if m["edit_count"]:
        flags.append(f"правок: {m['edit_count']}")
    if m["from"] == "user":
        flags.append("от пользователя")
    head = f"#{m['seq']} [id={m['message_id']}]" + (f" ({', '.join(flags)})" if flags else "")
    lines = [head]
    if m["photo_path"]:
        lines.append(f"  [фото: {m['photo_path']}]")
    lines += ["  " + ln for ln in (m["text"] or "(без текста)").splitlines()]
    for row in m["buttons"]:
        lines.append("  [" + " | ".join(
            b["text"] + (f" → {b['callback_data']}" if "callback_data" in b else f" ↗ {b.get('url', '')}")
            for b in row) + "]")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.fake_telegram.client", description=__doc__.splitlines()[0])
    ap.add_argument("--url", default=DEFAULT_URL, help="адрес фейкового сервера (или FAKE_TELEGRAM_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chat", help="показать сообщения бота")
    c.add_argument("user_id", type=int)
    c.add_argument("--since", type=int, default=0)
    c.add_argument("--all", action="store_true", help="включая сообщения пользователя")
    c.add_argument("--json", action="store_true")
    t = sub.add_parser("text", help="написать от имени пользователя")
    t.add_argument("user_id", type=int)
    t.add_argument("text")
    t.add_argument("--first-name")
    t.add_argument("--username")
    p = sub.add_parser("press", help="нажать кнопку")
    p.add_argument("user_id", type=int)
    p.add_argument("--button", help="текст кнопки")
    p.add_argument("--data", help="callback_data (нужен --message-id)")
    p.add_argument("--message-id", type=int)
    w = sub.add_parser("wait", help="дождаться нового сообщения бота с подстрокой")
    w.add_argument("user_id", type=int)
    w.add_argument("substring")
    w.add_argument("--timeout", type=float, default=30)
    lg = sub.add_parser("log", help="сырой лог вызовов бота")
    lg.add_argument("--since", type=int, default=0)
    sub.add_parser("reset", help="очистить состояние")
    a = ap.parse_args(argv)

    try:
        with FakeTelegramClient(a.url) as cl:
            if a.cmd == "chat":
                res = cl.chat(a.user_id, a.since, a.all)
                if a.json:
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                else:
                    print("\n".join(_fmt_message(m) for m in res["messages"]) or "(пусто)")
                    print(f"-- cursor={res['cursor']}")
            elif a.cmd == "text":
                print(json.dumps(cl.send_text(a.user_id, a.text, a.first_name, a.username), ensure_ascii=False))
            elif a.cmd == "press":
                if a.button is None and a.data is None:
                    ap.error("нужен --button или --data")
                print(json.dumps(cl.press(a.user_id, a.data, a.button, a.message_id), ensure_ascii=False))
            elif a.cmd == "wait":
                m = cl.wait_for(a.user_id, a.substring, a.timeout)
                print(_fmt_message(m))
                print(f"-- найдено через {m['found_after']:.1f} с")
            elif a.cmd == "log":
                print(json.dumps(cl.log(a.since), ensure_ascii=False, indent=2))
            elif a.cmd == "reset":
                cl.reset()
                print("ok")
    except (FakeTelegramError, TimeoutError, httpx.HTTPError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
