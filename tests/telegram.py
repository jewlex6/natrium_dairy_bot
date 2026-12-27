"""Тестовый транспорт Telegram: записывает исходящие вызовы Bot API и отвечает синтетикой."""

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count

import aiohttp
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.methods import (
    AnswerCallbackQuery, CopyMessage, DeleteMessage, EditMessageReplyMarkup, EditMessageText, SendMessage,
    SendMediaGroup, SendPhoto, TelegramMethod,
)
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, MessageId, Update, User

_ids = count(1000)


@dataclass
class Msg:
    """Сообщение бота в чате: текущий текст и клавиатура (с учётом правок)."""

    id: int
    text: str
    reply_markup: object = None


class RecordingSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.timeline: list[Msg] = []  # каждое успешное создание/правка сообщения, по порядку
        self._chat: dict[int, Msg] = {}  # что сейчас видно в чате (id → сообщение)
        self._failures: dict[type, list[BaseException]] = {}
        self.photos: list[bytes] = []  # содержимое отправленных картинок (sendPhoto), по порядку

    def fail_next(self, method_type: type, exc: BaseException) -> None:
        """Следующий вызов метода method_type бросит exc (вызов всё равно попадёт в calls)."""
        self._failures.setdefault(method_type, []).append(exc)

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        queue = self._failures.get(type(method))
        if queue:
            raise queue.pop(0)
        if isinstance(method, DeleteMessage):
            self._chat.pop(method.message_id, None)
            return True
        if isinstance(method, (SendMessage, EditMessageText)):
            mid = getattr(method, "message_id", None) or next(_ids)
            shown = Msg(mid, method.text, method.reply_markup)
            self.timeline.append(shown)
            self._chat[mid] = shown
            return Message(
                message_id=mid,
                date=datetime.now(UTC),
                chat=Chat(id=method.chat_id, type="private"),
                text=method.text,
            )
        if isinstance(method, SendPhoto):
            mid = next(_ids)
            if not isinstance(method.photo, str):
                self.photos.append(bytes(method.photo.data))  # BufferedInputFile
            shown = Msg(mid, method.caption or "", method.reply_markup)
            self.timeline.append(shown)
            self._chat[mid] = shown
            return Message(message_id=mid, date=datetime.now(UTC), chat=Chat(id=method.chat_id, type="private"),
                           caption=method.caption)
        if isinstance(method, SendMediaGroup):
            messages = []
            for media in method.media:
                mid = next(_ids)
                shown = Msg(mid, media.caption or "", None)
                self.timeline.append(shown)
                self._chat[mid] = shown
                messages.append(Message(message_id=mid, date=datetime.now(UTC),
                                        chat=Chat(id=method.chat_id, type="private"), caption=media.caption))
            return messages
        if isinstance(method, CopyMessage):
            mid = next(_ids)
            shown = Msg(mid, f"[копия поста {method.from_chat_id}/{method.message_id}]", method.reply_markup)
            self.timeline.append(shown)
            self._chat[mid] = shown
            return MessageId(message_id=mid)
        if isinstance(method, EditMessageReplyMarkup):
            current = self._chat.get(method.message_id)
            if current is not None:
                shown = Msg(current.id, current.text, method.reply_markup)
                self.timeline.append(shown)
                self._chat[current.id] = shown
            return True
        if isinstance(method, AnswerCallbackQuery):
            return True
        return True

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError
        yield b""

    async def close(self) -> None:
        pass

    def screen(self) -> list[Msg]:
        """Видимые сообщения бота: отправленные минус удалённые, с применёнными правками (по id)."""
        return sorted(self._chat.values(), key=lambda m: m.id)

    def sent(self, kind=SendMessage):
        return [c for c in self.calls if isinstance(c, kind)]


def _probe() -> SendMessage:
    return SendMessage(chat_id=1, text="x")


def net_error() -> TelegramNetworkError:
    return TelegramNetworkError(method=_probe(), message="сеть упала")


def not_sent_error(original: type[BaseException] = aiohttp.ClientConnectorError) -> TelegramNetworkError:
    """Соединение не установлено: так aiogram заворачивает ошибку aiohttp."""
    error = TelegramNetworkError(method=_probe(), message="нет соединения")
    error.original = original.__new__(original)
    return error


def server_error() -> TelegramServerError:
    return TelegramServerError(method=_probe(), message="Bad Gateway")


def forbidden() -> TelegramForbiddenError:
    return TelegramForbiddenError(method=_probe(), message="bot was blocked by the user")


def retry_after(seconds: int = 7) -> TelegramRetryAfter:
    return TelegramRetryAfter(method=_probe(), message="Too Many Requests", retry_after=seconds)


def make_bot() -> tuple[Bot, RecordingSession]:
    rec = RecordingSession()
    bot = Bot("123456:TEST-token", session=rec, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    return bot, rec


def tg_user(tid: int = 777, **kw) -> User:
    return User(id=tid, is_bot=False, first_name=kw.get("first_name", "Аня"),
                last_name=kw.get("last_name"), username=kw.get("username", "anya_test"), language_code="ru")


def command_update(text: str, user: User) -> Update:
    cmd = text.split()[0]
    return Update(update_id=next(_ids), message=Message(
        message_id=next(_ids), date=datetime.now(UTC), chat=Chat(id=user.id, type="private"),
        from_user=user, text=text, entities=[MessageEntity(type="bot_command", offset=0, length=len(cmd))],
    ))


def callback_update(data: str, user: User, message_id: int = 500, markup=None) -> Update:
    """markup — клавиатура сообщения, на котором нажата кнопка (как присылает Telegram)."""
    msg = Message(message_id=message_id, date=datetime.now(UTC), chat=Chat(id=user.id, type="private"), text="…",
                  reply_markup=markup)
    return Update(update_id=next(_ids), callback_query=CallbackQuery(
        id=str(next(_ids)), from_user=user, chat_instance="ci", message=msg, data=data,
    ))


def text_update(text: str, user: User) -> Update:
    """Обычное текстовое сообщение (не команда), например нажатие reply-кнопки."""
    return Update(update_id=next(_ids), message=Message(
        message_id=next(_ids), date=datetime.now(UTC), chat=Chat(id=user.id, type="private"),
        from_user=user, text=text,
    ))
