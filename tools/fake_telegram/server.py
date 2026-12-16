"""Фейковый Telegram Bot API для локальных прогонов бота без настоящего аккаунта.

Запуск: `.venv/bin/python -m tools.fake_telegram.server --port 8081 [--state-dir DIR]`.
Бот подключается через `TELEGRAM_API_BASE=http://127.0.0.1:8081`. Управляющий API (`/_control/...`)
позволяет программно «писать» от имени пользователя, «нажимать» кнопки и читать чат.

ТОЛЬКО для локальной проверки: сервер без авторизации, состояние лежит в памяти.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

log = logging.getLogger("fake_telegram")

BOT_ID = 123
BOT_USERNAME = "fake_natrium_bot"
_TAG_RE = re.compile(r"<[^>]+>")


class ApiError(Exception):
    """Ошибка в формате Bot API: ok=false, error_code, description."""

    def __init__(self, description: str, code: int = 400):
        super().__init__(description)
        self.description = description
        self.code = code


@dataclass
class Msg:
    """Сообщение в чате: бота или пользователя."""

    message_id: int
    chat_id: int
    from_user: bool
    date: float
    text: str = ""  # отображаемый текст (для HTML-режима теги вырезаны)
    raw: str = ""  # текст как отправлен
    is_caption: bool = False
    parse_mode: str | None = None
    markup: dict | None = None  # reply_markup как dict Bot API
    photo_path: str | None = None
    kind: str = "text"  # text | photo | copy
    deleted: bool = False
    edit_count: int = 0
    edited_ts: float | None = None
    created_rev: int = 0
    rev: int = 0  # номер последнего изменения (общий счётчик)
    history: list[dict] = field(default_factory=list)

    def buttons(self) -> list[list[dict]]:
        """Кнопки как список рядов `{"text", "callback_data"|"url"|...}`."""
        if not self.markup:
            return []
        rows = self.markup.get("inline_keyboard") or self.markup.get("keyboard") or []
        out = []
        for row in rows:
            out.append([b if isinstance(b, dict) else {"text": str(b)} for b in row])
        return out


def render_text(text: str, parse_mode: str | None) -> str:
    if parse_mode and parse_mode.lower() == "html":
        return html.unescape(_TAG_RE.sub("", text))
    return text


class State:
    """Состояние фейкового сервера: чаты, очередь апдейтов, лог вызовов."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.reset_all()
        self.cond = asyncio.Condition()

    def reset_all(self) -> None:
        self.chats: dict[int, dict[int, Msg]] = {}
        self.next_message_id: dict[int, int] = {}
        self.updates: list[dict] = []
        self.next_update_id = getattr(self, "next_update_id", 1000)  # не откатываем: бот помнит offset
        self.log: list[dict] = []
        self.rev = 0
        self.callback_answers: dict[int, list[dict]] = {}
        self.users: dict[int, dict] = {}
        self.callbacks: dict[str, dict] = {}

    # --- служебное ---------------------------------------------------------
    def bump(self) -> int:
        self.rev += 1
        return self.rev

    def add_log(self, method: str, params: dict, ok: bool, note: str | None = None) -> None:
        entry = {"seq": len(self.log) + 1, "ts": time.time(), "method": method, "params": params, "ok": ok}
        if note:
            entry["note"] = note
        self.log.append(entry)

    def new_message(self, chat_id: int, **kw: Any) -> Msg:
        mid = self.next_message_id.get(chat_id, 0) + 1
        self.next_message_id[chat_id] = mid
        rev = self.bump()
        msg = Msg(message_id=mid, chat_id=chat_id, date=time.time(), created_rev=rev, rev=rev, **kw)
        self.chats.setdefault(chat_id, {})[mid] = msg
        return msg

    def get_message(self, chat_id: int, message_id: int) -> Msg:
        msg = self.chats.get(chat_id, {}).get(message_id)
        if msg is None or msg.deleted:
            raise ApiError("Bad Request: message to edit not found")
        return msg

    def user(self, user_id: int) -> dict:
        return self.users.setdefault(
            user_id, {"id": user_id, "is_bot": False, "first_name": f"User{user_id}", "language_code": "ru"}
        )

    # --- представление в формате Bot API -------------------------------------
    def chat_obj(self, chat_id: int) -> dict:
        u = self.users.get(chat_id)
        out = {"id": chat_id, "type": "private"}
        if u:
            out["first_name"] = u["first_name"]
            if u.get("username"):
                out["username"] = u["username"]
        return out

    def message_obj(self, m: Msg) -> dict:
        if m.from_user:
            frm = dict(self.user(m.chat_id))
        else:
            frm = {"id": BOT_ID, "is_bot": True, "first_name": "Fake Natrium", "username": BOT_USERNAME}
        out: dict[str, Any] = {
            "message_id": m.message_id,
            "from": frm,
            "chat": self.chat_obj(m.chat_id),
            "date": int(m.date),
        }
        if m.is_caption:
            out["caption"] = m.text
        else:
            out["text"] = m.text
        if m.photo_path is not None:
            out["photo"] = [{"file_id": f"fake-photo-{m.chat_id}-{m.message_id}",
                             "file_unique_id": f"u{m.chat_id}x{m.message_id}", "width": 100, "height": 100}]
        if m.markup and "inline_keyboard" in m.markup:
            out["reply_markup"] = {"inline_keyboard": m.markup["inline_keyboard"]}
        if m.edited_ts:
            out["edit_date"] = int(m.edited_ts)
        return out

    def public_message(self, m: Msg) -> dict:
        """Представление сообщения для /_control/.../chat."""
        return {
            "seq": m.created_rev,
            "rev": m.rev,
            "message_id": m.message_id,
            "from": "user" if m.from_user else "bot",
            "kind": m.kind,
            "text": m.text,
            "raw": m.raw,
            "is_caption": m.is_caption,
            "buttons": m.buttons(),
            "photo_path": m.photo_path,
            "deleted": m.deleted,
            "edit_count": m.edit_count,
            "ts": m.date,
            "edited_ts": m.edited_ts,
            "history": m.history,
        }

    # --- апдейты -------------------------------------------------------------
    async def push_update(self, kind: str, payload: dict) -> dict:
        async with self.cond:
            self.next_update_id += 1
            upd = {"update_id": self.next_update_id, kind: payload}
            self.updates.append(upd)
            self.cond.notify_all()
        return upd


# --- разбор параметров ---------------------------------------------------------
_JSON_FIELDS = {"reply_markup", "entities", "caption_entities", "allowed_updates", "commands", "link_preview_options",
                "reply_parameters", "scope"}


async def read_params(request: web.Request, state: State) -> tuple[dict, dict[str, tuple[str, bytes]]]:
    """Параметры метода из JSON, form-urlencoded или multipart. Файлы: имя поля -> (имя файла, байты)."""
    params: dict[str, Any] = {}
    files: dict[str, tuple[str, bytes]] = {}
    ctype = request.content_type
    if ctype == "application/json":
        if request.can_read_body:
            body = await request.json()
            if isinstance(body, dict):
                params.update(body)
    elif ctype == "multipart/form-data":
        reader = await request.multipart()
        async for part in reader:
            if part.name is None:
                continue
            if part.filename is not None:
                files[part.name] = (part.filename, bytes(await part.read(decode=False)))
            else:
                params[part.name] = (await part.text())
    elif request.can_read_body:
        form = await request.post()
        for k, v in form.items():
            params[k] = v if isinstance(v, str) else str(v)
    for key in _JSON_FIELDS:
        v = params.get(key)
        if isinstance(v, str):
            try:
                params[key] = json.loads(v)
            except ValueError:
                pass
    return params, files


def _int(params: dict, key: str, required: bool = True) -> int | None:
    v = params.get(key)
    if v is None or v == "":
        if required:
            raise ApiError(f"Bad Request: {key} is empty")
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError(f"Bad Request: invalid {key}") from None


def _chat_id(params: dict) -> int:
    try:
        return int(params.get("chat_id"))
    except (TypeError, ValueError):
        raise ApiError("Bad Request: chat not found") from None


def _markup(p: dict) -> dict | None:
    """reply_markup из параметров в нормальном виде; пустая inline-клавиатура = нет клавиатуры."""
    rm = p.get("reply_markup")
    if not isinstance(rm, dict):
        return None
    if "inline_keyboard" in rm:
        return {"inline_keyboard": rm["inline_keyboard"]} if rm["inline_keyboard"] else None
    return rm or None


def _clean_for_log(params: dict, files: dict) -> dict:
    out = dict(params)
    if files:
        out["_files"] = {k: {"filename": name, "size": len(data)} for k, (name, data) in files.items()}
    return out


# --- методы Bot API ---------------------------------------------------------------
class BotApi:
    def __init__(self, state: State):
        self.s = state

    async def getme(self, p, f):
        return {"id": BOT_ID, "is_bot": True, "first_name": "Fake Natrium", "username": BOT_USERNAME,
                "can_join_groups": True, "can_read_all_group_messages": False, "supports_inline_queries": False,
                "supports_guest_queries": False, "needs_inline_query_location": False,
                "can_connect_to_business": False, "has_main_web_app": False, "has_topics_enabled": False,
                "allows_users_to_create_topics": False, "has_topic_sidebar": False, "can_manage_bots": False,
                "supports_join_request_queries": False}

    async def deletewebhook(self, p, f):
        return True

    async def setmycommands(self, p, f):
        return True

    async def getupdates(self, p, f):
        s = self.s
        offset = _int(p, "offset", required=False)
        timeout = _int(p, "timeout", required=False) or 0
        limit = _int(p, "limit", required=False) or 100
        allowed = p.get("allowed_updates")
        deadline = time.monotonic() + timeout

        def collect() -> list[dict]:
            if offset is not None:
                s.updates = [u for u in s.updates if u["update_id"] >= offset]
            if allowed:
                s.updates = [u for u in s.updates if any(k in allowed for k in u)]
            return s.updates[:limit]

        async with s.cond:
            while True:
                found = collect()
                remaining = deadline - time.monotonic()
                if found or remaining <= 0:
                    return found
                try:
                    await asyncio.wait_for(s.cond.wait(), remaining)
                except asyncio.TimeoutError:
                    return collect()

    async def sendmessage(self, p, f):
        s = self.s
        chat_id = _chat_id(p)
        text = p.get("text")
        if not text:
            raise ApiError("Bad Request: message text is empty")
        pm = p.get("parse_mode")
        msg = s.new_message(chat_id, from_user=False, raw=text, text=render_text(text, pm), parse_mode=pm,
                            markup=_markup(p))
        return s.message_obj(msg)

    async def sendphoto(self, p, f):
        s = self.s
        chat_id = _chat_id(p)
        photo = p.get("photo")
        if photo is None:
            raise ApiError("Bad Request: there is no photo in the request")
        data: bytes | None = None
        fname = "photo.bin"
        if isinstance(photo, str) and photo.startswith("attach://") and photo[9:] in f:
            fname, data = f[photo[9:]]
        elif "photo" in f:
            fname, data = f["photo"]
        caption = p.get("caption") or ""
        pm = p.get("parse_mode")
        msg = s.new_message(chat_id, from_user=False, raw=caption, text=render_text(caption, pm), parse_mode=pm,
                            is_caption=True, kind="photo", markup=_markup(p))
        if data is not None:
            ext = Path(fname).suffix or ".bin"
            if ext == ".bin" and data[:8] == b"\x89PNG\r\n\x1a\n":
                ext = ".png"
            elif ext == ".bin" and data[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            path = s.state_dir / "photos" / f"{chat_id}_{msg.message_id}{ext}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            msg.photo_path = str(path.resolve())
        else:
            msg.photo_path = f"(file_id/url) {photo}"
        return s.message_obj(msg)

    async def copymessage(self, p, f):
        s = self.s
        chat_id = _chat_id(p)
        src = p.get("from_chat_id")
        mid = _int(p, "message_id")
        msg = s.new_message(chat_id, from_user=False, kind="copy", raw=f"[копия поста {src}/{mid}]",
                            text=f"[копия поста {src}/{mid}]", markup=_markup(p))
        return {"message_id": msg.message_id}

    async def editmessagetext(self, p, f):
        s = self.s
        if p.get("inline_message_id"):
            return True
        chat_id = _chat_id(p)
        msg = s.get_message(chat_id, _int(p, "message_id"))
        text = p.get("text")
        if not text:
            raise ApiError("Bad Request: message text is empty")
        pm = p.get("parse_mode")
        new_text = render_text(text, pm)
        new_markup = _markup(p)
        if msg.kind == "photo":
            raise ApiError("Bad Request: there is no text in the message to edit")
        if new_text == msg.text and new_markup == (msg.markup or None):
            raise ApiError("Bad Request: message is not modified: specified new message content and reply markup "
                           "are exactly the same as a current content and reply markup of the message")
        self._remember(msg)
        msg.raw, msg.text, msg.parse_mode, msg.markup = text, new_text, pm, new_markup
        self._touch(msg)
        return s.message_obj(msg)

    async def editmessagereplymarkup(self, p, f):
        s = self.s
        if p.get("inline_message_id"):
            return True
        msg = s.get_message(_chat_id(p), _int(p, "message_id"))
        new_markup = _markup(p)
        if new_markup == (msg.markup or None):
            raise ApiError("Bad Request: message is not modified: specified new message content and reply markup "
                           "are exactly the same as a current content and reply markup of the message")
        self._remember(msg)
        msg.markup = new_markup
        self._touch(msg)
        return s.message_obj(msg)

    async def editmessagecaption(self, p, f):
        s = self.s
        msg = s.get_message(_chat_id(p), _int(p, "message_id"))
        caption = p.get("caption") or ""
        pm = p.get("parse_mode")
        self._remember(msg)
        msg.raw, msg.text, msg.parse_mode = caption, render_text(caption, pm), pm
        if "reply_markup" in p:
            msg.markup = _markup(p)
        self._touch(msg)
        return s.message_obj(msg)

    async def deletemessage(self, p, f):
        s = self.s
        chat_id = _chat_id(p)
        msg = s.chats.get(chat_id, {}).get(_int(p, "message_id"))
        if msg is None or msg.deleted:
            raise ApiError("Bad Request: message to delete not found")
        msg.deleted = True
        msg.rev = s.bump()
        return True

    async def answercallbackquery(self, p, f):
        s = self.s
        cb = s.callbacks.get(str(p.get("callback_query_id")))
        entry = {"ts": time.time(), "text": p.get("text"), "show_alert": bool(p.get("show_alert")),
                 "callback_data": cb["data"] if cb else None}
        if cb:
            s.callback_answers.setdefault(cb["chat_id"], []).append(entry)
        return True

    def _remember(self, msg: Msg) -> None:
        msg.history.append({"ts": msg.edited_ts or msg.date, "text": msg.text, "buttons": msg.buttons()})

    def _touch(self, msg: Msg) -> None:
        msg.edit_count += 1
        msg.edited_ts = time.time()
        msg.rev = self.s.bump()


STATE_KEY = web.AppKey("state", State)
API_KEY = web.AppKey("api", BotApi)


async def bot_method(request: web.Request) -> web.Response:
    state: State = request.app[STATE_KEY]
    api: BotApi = request.app[API_KEY]
    method = request.match_info["method"]
    params, files = await read_params(request, state)
    handler = getattr(api, method.lower(), None) if re.fullmatch(r"[A-Za-z]+", method) else None
    if handler is None or method.startswith("_"):
        state.add_log(method, _clean_for_log(params, files), True, "неизвестный метод, ответ ok=true")
        return web.json_response({"ok": True, "result": True})
    try:
        result = await handler(params, files)
    except ApiError as e:
        state.add_log(method, _clean_for_log(params, files), False, e.description)
        return web.json_response({"ok": False, "error_code": e.code, "description": e.description}, status=e.code)
    if method.lower() != "getupdates":  # long polling засоряет лог
        state.add_log(method, _clean_for_log(params, files), True)
    return web.json_response({"ok": True, "result": result})


# --- управляющий API ----------------------------------------------------------------
def _bad(msg: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": msg}, status=status)


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _user_id(request: web.Request) -> int:
    try:
        return int(request.match_info["user_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="user_id должен быть числом") from None


async def control_text(request: web.Request) -> web.Response:
    s: State = request.app[STATE_KEY]
    uid = _user_id(request)
    body = await _body(request)
    text = body.get("text")
    if not text:
        return _bad("нужно поле text")
    u = s.user(uid)
    if body.get("first_name"):
        u["first_name"] = body["first_name"]
    if body.get("username"):
        u["username"] = body["username"]
    msg = s.new_message(uid, from_user=True, raw=text, text=text)
    obj = s.message_obj(msg)
    if text.startswith("/"):
        cmd = text.split(None, 1)[0]
        obj["entities"] = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
    upd = await s.push_update("message", obj)
    return web.json_response({"ok": True, "message_id": msg.message_id, "update_id": upd["update_id"]})


def _find_button(msg: Msg, data: str | None, text: str | None) -> dict | None:
    for row in msg.buttons():
        for b in row:
            if data is not None and b.get("callback_data") == data:
                return b
            if text is not None and b.get("text") == text:
                return b
    return None


async def control_press(request: web.Request) -> web.Response:
    s: State = request.app[STATE_KEY]
    uid = _user_id(request)
    body = await _body(request)
    data, button_text, mid = body.get("data"), body.get("button_text"), body.get("message_id")
    if data is None and button_text is None:
        return _bad("нужно data или button_text")
    chat = s.chats.get(uid, {})
    target: Msg | None = None
    button: dict | None = None
    if mid is not None:
        target = chat.get(int(mid))
        if target is None or target.deleted or target.from_user:
            return _bad(f"сообщение бота {mid} не найдено", 404)
        button = _find_button(target, data, button_text)
    else:
        if data is not None:
            return _bad("для data нужен message_id")
        for m in sorted(chat.values(), key=lambda m: m.message_id, reverse=True):
            if m.from_user or m.deleted:
                continue
            button = _find_button(m, None, button_text)
            if button:
                target = m
                break
    if target is None or button is None:
        return _bad("кнопка не найдена", 404)
    if "callback_data" not in button:
        return _bad(f"у кнопки «{button.get('text')}» нет callback_data (url: {button.get('url')})", 400)
    cb_id = str(int(time.time() * 1000)) + str(s.rev)
    cb_data = button["callback_data"]
    s.callbacks[cb_id] = {"data": cb_data, "chat_id": uid}
    payload = {"id": cb_id, "from": dict(s.user(uid)), "message": s.message_obj(target),
               "chat_instance": str(uid), "data": cb_data}
    upd = await s.push_update("callback_query", payload)
    return web.json_response({"ok": True, "callback_data": cb_data, "message_id": target.message_id,
                              "button_text": button.get("text"), "update_id": upd["update_id"]})


async def control_chat(request: web.Request) -> web.Response:
    s: State = request.app[STATE_KEY]
    uid = _user_id(request)
    try:
        since = int(request.query.get("since", 0))
    except ValueError:
        return _bad("since должен быть числом")
    include_user = request.query.get("all") in ("1", "true")
    msgs = [m for m in s.chats.get(uid, {}).values() if m.rev > since and (include_user or not m.from_user)]
    msgs.sort(key=lambda m: m.created_rev)
    return web.json_response({"ok": True, "cursor": s.rev, "messages": [s.public_message(m) for m in msgs],
                              "callback_answers": s.callback_answers.get(uid, [])})


async def control_log(request: web.Request) -> web.Response:
    s: State = request.app[STATE_KEY]
    try:
        since = int(request.query.get("since", 0))
    except ValueError:
        return _bad("since должен быть числом")
    return web.json_response({"ok": True, "cursor": len(s.log), "log": [e for e in s.log if e["seq"] > since]})


async def control_reset(request: web.Request) -> web.Response:
    request.app[STATE_KEY].reset_all()
    return web.json_response({"ok": True})


def make_app(state_dir: Path | None = None) -> web.Application:
    state_dir = state_dir or Path(tempfile.mkdtemp(prefix="fake_telegram_"))
    state_dir.mkdir(parents=True, exist_ok=True)
    app = web.Application(client_max_size=64 * 1024 * 1024)
    state = State(state_dir)
    app[STATE_KEY] = state
    app[API_KEY] = BotApi(state)
    app.router.add_route("*", "/bot{token}/{method}", bot_method)
    app.router.add_post("/_control/users/{user_id}/text", control_text)
    app.router.add_post("/_control/users/{user_id}/press", control_press)
    app.router.add_get("/_control/users/{user_id}/chat", control_chat)
    app.router.add_get("/_control/log", control_log)
    app.router.add_post("/_control/reset", control_reset)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Фейковый Telegram Bot API (только для локальных прогонов)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--state-dir", type=Path, default=None, help="каталог для картинок (по умолчанию временный)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = make_app(args.state_dir)
    log.info("Фейковый Bot API на http://%s:%s, каталог состояния: %s", args.host, args.port, app[STATE_KEY].state_dir)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
