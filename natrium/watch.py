"""Сторож: пишет в Telegram о сбоях службы. `natrium-watch [--test]`.

Отдельный процесс: упавший бот о себе не сообщит. Обновления Telegram не читает, поэтому боту не мешает.
"""

import argparse
import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.clock import Clock, SystemClock
from natrium.config import Settings, get_settings
from natrium.db import make_engine, make_session_factory
from natrium.models import ServiceOutage, ServiceState, TelegramUser
from natrium.runtime_guard import ServiceNotReady, explain_not_ready
from natrium.runtime_logging import describe_error, protect_runtime_logs
from natrium.services.service_state import OUTAGE_AFTER

log = logging.getLogger("natrium.watch")

CHECK_EVERY = timedelta(minutes=1)
# Больше порога простоя: долгая рассылка тоже задерживает отметку об исправном проходе.
ALERT_AFTER = timedelta(minutes=10)
# Копия делается раз в сутки; два часа сверху — на долгий дамп.
BACKUP_STALE_AFTER = timedelta(hours=26)
REQUEST_LIMIT = 10
REFUSED = (400, 403)  # чата нет или бот заблокирован: повтор не поможет

BOT = "Бот"
REASONS = {
    "bot": "процесс бота не работает",
    "telegram": "Telegram не отвечает",
    "scheduler": "ошибка в рассылке чек-листов",
    "database": "база данных не отвечает",
}


@dataclass
class Trouble:
    since: datetime
    seen: datetime
    reason: str
    announced: bool = False


class BotApi:
    """Запросы к Bot API напрямую: aiogram занял бы ещё 100 МБ памяти ради двух методов."""

    def __init__(self, settings: Settings) -> None:
        assert settings.bot_token is not None
        base = (settings.telegram_api_base or "https://api.telegram.org").rstrip("/")
        self.url = f"{base}/bot{settings.bot_token.get_secret_value()}"

    async def call(self, method: str, **params: int | str) -> int:
        """Код ответа. Адрес с токеном есть в тексте ошибок aiohttp: в журнал — только describe_error."""
        timeout = aiohttp.ClientTimeout(total=REQUEST_LIMIT)
        async with (
            aiohttp.ClientSession(timeout=timeout) as http,
            http.post(f"{self.url}/{method}", json=params) as response,
        ):
            return response.status


def _duration(period: timedelta) -> str:
    hours, minutes = divmod(max(1, round(period.total_seconds() / 60)), 60)
    return " ".join(part for part in (f"{hours} ч" if hours else "", f"{minutes} мин" if minutes else "") if part)


class Watch:
    def __init__(
        self, api: BotApi, session_factory: async_sessionmaker[AsyncSession], clock: Clock, *,
        recipient: str, timezone: str, pages: dict[str, str],
    ) -> None:
        self.api = api
        self.session_factory = session_factory
        self.clock = clock
        self.recipient = recipient.strip().removeprefix("@").lower()
        self.zone = ZoneInfo(timezone)
        self.pages = pages
        self.chat_id = int(self.recipient) if self.recipient.isdecimal() else None
        self.missing_logged = False
        self.troubles: dict[str, Trouble] = {}
        self.outbox: list[str] = []  # во время сбоя Telegram сообщения ждут, пока он вернётся
        self.last_ok_at: datetime | None = None
        self.backup_reported = False
        # Простой, закончившийся прямо перед запуском сторожа (перезагрузка сервера), тоже важен.
        self.reported_until = clock.now() - OUTAGE_AFTER

    async def check(self) -> None:
        await self._check_bot()
        opened = await asyncio.gather(*(self._opens(name, url) for name, url in self.pages.items()))
        for name, ok in zip(self.pages, opened, strict=True):
            self._note(name, None if ok else "страница не открывается")
        await self.flush()

    async def _check_bot(self) -> None:
        try:
            async with asyncio.timeout(REQUEST_LIMIT), self.session_factory() as session:
                state = await session.get(ServiceState, 1)
                ended = list((await session.scalars(
                    select(ServiceOutage).where(ServiceOutage.ended_at > self.reported_until)
                    .order_by(ServiceOutage.ended_at)
                )).all())
                await self._find_chat(session)
        except Exception as error:  # noqa: BLE001 — без базы бот тоже не работает
            log.warning("База не отвечает: %s", describe_error(error))
            self._note(BOT, REASONS["database"], self.last_ok_at)
            return
        now = self.clock.now()
        self._note_backup(state.last_backup_at if state else None, now)
        self.last_ok_at = state.last_ok_at if state else None
        if self.last_ok_at is None or now - self.last_ok_at >= ALERT_AFTER:
            recent = state is not None and state.failure_at is not None and now - state.failure_at <= OUTAGE_AFTER
            self._note(BOT, REASONS[state.failure_reason if recent else "bot"], self.last_ok_at)
            return
        if ended:
            # Точные границы — из журнала простоев; туда попадают и сбои короче ALERT_AFTER.
            trouble = self.troubles.pop(BOT, None)
            for outage in ended:
                if trouble is not None and trouble.announced:
                    self._recovered(BOT, outage.started_at, outage.ended_at)
                else:
                    self._missed(outage)
            self.reported_until = ended[-1].ended_at
        self._note(BOT, None)

    def _note_backup(self, last: datetime | None, now: datetime) -> None:
        if last is None:  # копии не настроены
            return
        stale = now - last > BACKUP_STALE_AFTER
        if stale == self.backup_reported:
            return
        self.backup_reported = stale
        if stale:
            self._add(
                "❗️ ВАЖНО\nРезервная копия базы давно не делалась.\n"
                f"Последняя удачная — {self._time(last)}."
            )
        else:
            self._add(f"✅ Резервная копия снова сделана: {self._time(last)}.")

    async def _find_chat(self, session: AsyncSession) -> None:
        if self.chat_id is not None:
            return
        self.chat_id = await session.scalar(
            select(TelegramUser.telegram_id).where(func.lower(TelegramUser.username) == self.recipient)
            .order_by(TelegramUser.last_seen_at.desc()).limit(1)
        )
        if self.chat_id is None and not self.missing_logged:
            self.missing_logged = True
            log.warning("Получатель оповещений не найден: он должен нажать /start в боте")

    async def _opens(self, name: str, url: str) -> bool:
        try:
            timeout = aiohttp.ClientTimeout(total=REQUEST_LIMIT)
            async with aiohttp.ClientSession(timeout=timeout) as http, http.get(url) as response:
                if response.status == 200:
                    return True
                log.warning("%s: ответ %s", name, response.status)
        except Exception as error:  # noqa: BLE001 — любая ошибка значит, что страница не открылась
            log.warning("%s не открывается: %s", name, describe_error(error))
        return False

    def _note(self, name: str, reason: str | None, since: datetime | None = None) -> None:
        """Учитывает результат проверки. О сбое сообщает один раз, о возвращении — если сообщал о сбое."""
        now = self.clock.now()
        if reason is None:
            trouble = self.troubles.pop(name, None)
            if trouble is not None and trouble.announced:
                self._recovered(name, trouble.since, now)
            return
        trouble = self.troubles.setdefault(name, Trouble(since or now, now, reason))
        trouble.reason = reason
        # Вторая проверка подряд: после перезагрузки сервера бот может ещё только запускаться.
        if trouble.announced or now - trouble.since < ALERT_AFTER or now - trouble.seen < CHECK_EVERY:
            return
        trouble.announced = True
        self._add(f"❗️ ВАЖНО\n{name} не работает с {self._time(trouble.since)}.\nПричина: {reason}.")

    def _missed(self, outage: ServiceOutage) -> None:
        self._add(
            f"❗️ ВАЖНО\n{BOT} не работал {self._period(outage.started_at, outage.ended_at)}.\n"
            f"Причина: {REASONS[outage.reason]}.\nСейчас работает."
        )

    def _recovered(self, name: str, since: datetime, until: datetime) -> None:
        self._add(f"✅ {name} снова работает.\nСбой был {self._period(since, until)}.")

    def _time(self, at: datetime) -> str:
        return f"{at.astimezone(self.zone):%d.%m %H:%M (%Z)}"

    def _period(self, since: datetime, until: datetime) -> str:
        return f"с {self._time(since)} до {self._time(until)}, {_duration(until - since)}"

    def _add(self, text: str) -> None:
        log.warning("Оповещение: %s", text.replace("\n", " "))
        self.outbox.append(text)

    async def flush(self) -> None:
        if not self.outbox or self.chat_id is None:
            return
        try:
            # Зависший Telegram мог бы принять каждую повторную отправку: сначала проверяем, что он отвечает.
            status = await self.api.call("getMe")
            while status == 200 and self.outbox:
                status = await self.api.call("sendMessage", chat_id=self.chat_id, text=self.outbox[0])
                if status in REFUSED:
                    log.error("Оповещение не принято: получатель не писал боту или заблокировал его")
                    status = 200
                if status == 200:
                    self.outbox.pop(0)
            if status != 200:
                log.warning("Оповещение ждёт: Telegram ответил %s", status)
        except Exception as error:  # noqa: BLE001 — повтор при следующей проверке; лучше дважды, чем ни разу
            log.warning("Оповещение ждёт: Telegram не отвечает: %s", describe_error(error))


def make_watch(api: BotApi, session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> Watch:
    pages = {"Mini App": settings.diary_url.rstrip("/") + "/healthz"}
    if settings.admin_health_url:
        pages["Админка"] = settings.admin_health_url
    return Watch(
        api, session_factory, SystemClock(), recipient=settings.alert_telegram or "",
        timezone=settings.default_timezone, pages=pages,
    )


async def send_test(watch: Watch) -> None:
    await watch.check()
    if watch.chat_id is None:
        raise ServiceNotReady("Получатель не найден: проверьте ALERT_TELEGRAM, он должен нажать /start в боте")
    lines = [f"{name}: {trouble.reason}" for name, trouble in watch.troubles.items()] or ["Всё работает."]
    text = "\n".join(["❗️ ВАЖНО", "Это проверка оповещений.", *lines])
    if (status := await watch.api.call("sendMessage", chat_id=watch.chat_id, text=text)) != 200:
        raise ServiceNotReady(f"Telegram не принял сообщение: ответ {status}")
    log.info("Проверочное сообщение отправлено. %s", " ".join(lines))


async def main(*, test: bool = False) -> None:
    settings = get_settings()
    if not settings.alert_telegram:
        if test:
            raise ServiceNotReady("ALERT_TELEGRAM не задан")
        log.warning("ALERT_TELEGRAM не задан: оповещения о сбоях выключены")
        await asyncio.Event().wait()  # выход Docker счёл бы сбоем и перезапускал бы контейнер
    if settings.bot_token is None or not settings.bot_token.get_secret_value():
        raise ServiceNotReady("BOT_TOKEN не задан")
    engine = make_engine(settings.database_url, hide_parameters=True, pool_size=1, max_overflow=0)
    try:
        watch = make_watch(BotApi(settings), make_session_factory(engine), settings)
        if test:
            await send_test(watch)
            return
        log.info("Сторож запущен")
        while True:
            try:
                await watch.check()
            except Exception as error:  # noqa: BLE001 — одна неудачная проверка не должна останавливать сторожа
                log.error("Сбой проверки: %s", describe_error(error))
            await asyncio.sleep(CHECK_EVERY.total_seconds())
    finally:
        await engine.dispose()


def run() -> None:
    parser = argparse.ArgumentParser(prog="natrium-watch")
    parser.add_argument("--test", action="store_true", help="проверить всё один раз и отправить пробное сообщение")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    protect_runtime_logs()
    with suppress(KeyboardInterrupt):
        try:
            asyncio.run(main(test=args.test))
        except ServiceNotReady as error:
            raise SystemExit(explain_not_ready(error)) from None
        except Exception as error:
            raise SystemExit(f"Сбой сторожа: {describe_error(error)}") from None


if __name__ == "__main__":
    run()
