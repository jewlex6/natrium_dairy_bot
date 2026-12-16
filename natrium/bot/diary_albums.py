"""Bounded, single-poller collection of Telegram album updates."""

import asyncio
from dataclasses import dataclass, field

from aiogram.types import Message

from natrium.services.nutrition.media import MAX_PHOTOS

# Leave time for a short voice reply without holding a database transaction.
ALBUM_WINDOW = 6
ALBUM_RETENTION = 30 * 60
MAX_ALBUMS = 4096
AlbumKey = tuple[int, int, str]


@dataclass
class Album:
    token: str
    deadline: float
    photos: dict[int, Message] = field(default_factory=dict)
    voice: Message | None = None
    invalid: bool = False
    last_message_id: int = 0

    async def wait(self) -> None:
        await asyncio.sleep(max(0, self.deadline - asyncio.get_running_loop().time()))

    def add(self, message: Message) -> None:
        self.last_message_id = max(self.last_message_id, message.message_id)
        if message.media_group_id:
            if message.message_id in self.photos:
                return
            if not message.photo or len(self.photos) == MAX_PHOTOS:
                self.invalid = True
            else:
                self.photos[message.message_id] = message
        elif self.voice is None:
            self.voice = message


class AlbumCollector:
    def __init__(self) -> None:
        self.collecting: dict[AlbumKey, Album] = {}
        self.closed: dict[AlbumKey, float] = {}

    def add(self, key: AlbumKey, token: str, message: Message, now: float) -> tuple[Album | None, bool]:
        # Keep completed keys in insertion order and refuse new groups at capacity.
        # Evicting a live key would let a delayed part reopen its album.
        while self.closed and next(iter(self.closed.values())) <= now:
            del self.closed[next(iter(self.closed))]
        if key in self.closed:
            return None, False
        album = self.collecting.get(key)
        if album is not None:
            if now < album.deadline and token == album.token:
                album.add(message)
            return None, False
        if len(self.collecting) + len(self.closed) >= MAX_ALBUMS:
            return None, True
        album = self.collecting[key] = Album(token, now + ALBUM_WINDOW)
        album.add(message)
        return album, False

    def close(self, key: AlbumKey, now: float) -> None:
        del self.collecting[key]
        self.closed[key] = now + ALBUM_RETENTION
