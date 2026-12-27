"""Сторож: оповещения о сбоях в Telegram."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from pydantic import SecretStr
from sqlalchemy.dialects.postgresql import insert

from natrium import watch as watch_module
from natrium.models import ServiceState, TelegramUser
from natrium.runtime_guard import ServiceNotReady
from natrium.services import service_state
from natrium.watch import BotApi, Watch, main, make_watch, send_test

OWNER = 700100


class Phone:
    """Bot API и телефон получателя: что дошло, чем отвечает сервер."""

    def __init__(self):
        self.texts, self.chats, self.attempts = [], [], 0
        self.up, self.status = True, 200

    async def call(self, method, **params):
        self.attempts += method == "sendMessage"
        if not self.up:
            raise OSError("synthetic-secret")
        if method == "getMe":
            return 200
        if self.status == 200:
            self.chats.append(params["chat_id"])
            self.texts.append(params["text"])
        return self.status


@pytest.fixture
def phone():
    return Phone()


@pytest.fixture
async def owner(session_factory):
    async with session_factory.begin() as session:
        session.add(TelegramUser(telegram_id=OWNER, username="Synthetic_Owner"))


@pytest.fixture
def make(session_factory, clock, phone, owner):
    def build(*, recipient="@synthetic_owner", pages=None, sessions=None):
        return Watch(phone, sessions or session_factory, clock, recipient=recipient,
                     timezone="Europe/Moscow", pages=pages or {})

    return build


@pytest.fixture
def bot_pass(session_factory, clock):
    async def run(*, telegram_ok=True, failure=None):
        now = clock.now()
        async with session_factory.begin() as session:
            await service_state.start_pass(session, now, telegram_ok=telegram_ok)
        async with session_factory.begin() as session:
            if failure or not telegram_ok:
                await service_state.record_failure(session, now, failure or "telegram")
            else:
                await service_state.finish_healthy_pass(session, now, now)

    return run


async def minutes(watch, clock, count, each=None):
    for _ in range(count):
        clock.advance(minutes=1)
        if each is not None:
            await each()
        await watch.check()


async def test_healthy_bot_is_silent(make, clock, phone, bot_pass):
    await bot_pass()
    await minutes(make(), clock, 30, bot_pass)
    assert phone.texts == []


async def test_stopped_bot_is_reported_once_and_then_recovery(make, clock, phone, bot_pass):
    await bot_pass()
    watch = make()
    await minutes(watch, clock, 9)
    assert phone.texts == []
    await minutes(watch, clock, 11)
    assert phone.texts == ["❗️ ВАЖНО\nБот не работает с 08.12 12:00 (MSK).\nПричина: процесс бота не работает."]
    assert phone.chats == [OWNER]
    await bot_pass()
    await minutes(watch, clock, 5, bot_pass)
    assert phone.texts[1:] == [
        "✅ Бот снова работает.\nСбой был с 08.12 12:00 (MSK) до 08.12 12:20 (MSK), 20 мин."
    ]


async def test_failing_scheduler_names_the_reason(make, clock, phone, bot_pass):
    await bot_pass()
    await minutes(make(), clock, 12, lambda: bot_pass(failure="scheduler"))
    [text] = phone.texts
    assert "Причина: ошибка в рассылке чек-листов." in text


async def test_messages_wait_until_telegram_returns(make, clock, phone, bot_pass):
    await bot_pass()
    watch = make()
    phone.up = False
    await minutes(watch, clock, 15, lambda: bot_pass(telegram_ok=False))
    assert phone.attempts == 0  # зависший Telegram доставил бы каждую попытку
    phone.up = True
    await minutes(watch, clock, 3, bot_pass)
    [broken, fixed] = phone.texts
    assert "не работает с 08.12 12:00 (MSK).\nПричина: Telegram не отвечает." in broken
    assert "до 08.12 12:16 (MSK), 16 мин." in fixed


@pytest.mark.parametrize("status", [429, 502])
async def test_temporary_refusal_is_retried(make, clock, phone, bot_pass, status):
    await bot_pass()
    watch = make()
    phone.status = status
    await minutes(watch, clock, 12)
    assert (phone.attempts, phone.texts) == (2, [])
    phone.status = 200
    await minutes(watch, clock, 3)
    assert len(phone.texts) == 1


async def test_outage_shorter_than_alert_is_reported_after_it(make, clock, phone, bot_pass):
    await bot_pass()
    watch = make()
    await minutes(watch, clock, 7)
    await bot_pass()
    await minutes(watch, clock, 5, bot_pass)
    assert phone.texts == [
        "❗️ ВАЖНО\nБот не работал с 08.12 12:00 (MSK) до 08.12 12:07 (MSK), 7 мин.\n"
        "Причина: процесс бота не работает.\nСейчас работает."
    ]


@pytest.mark.parametrize("bot_first", [True, False])
async def test_server_reboot_is_one_message(make, clock, phone, bot_pass, bot_first):
    await bot_pass()
    clock.advance(hours=8, minutes=5)
    if bot_first:
        await bot_pass()
        clock.advance(seconds=20)
    watch = make()
    await watch.check()
    await minutes(watch, clock, 5, bot_pass)
    [text] = phone.texts
    assert text.startswith("❗️ ВАЖНО\nБот не работал с 08.12 12:00 (MSK) до") and "8 ч " in text


async def test_old_outage_is_not_repeated_after_restart(make, clock, phone, bot_pass):
    await bot_pass()
    clock.advance(minutes=30)
    await bot_pass()
    for _ in range(3):
        clock.advance(minutes=2)
        await bot_pass()
    await minutes(make(), clock, 5, bot_pass)
    assert phone.texts == []


async def test_dead_database_is_reported(make, session_factory, clock, phone, bot_pass):
    await bot_pass()
    watch = make()
    await watch.check()

    def broken():
        raise OSError("synthetic-secret")

    watch.session_factory = broken
    await minutes(watch, clock, 12)
    assert phone.texts == ["❗️ ВАЖНО\nБот не работает с 08.12 12:00 (MSK).\nПричина: база данных не отвечает."]
    watch.session_factory = session_factory
    await minutes(watch, clock, 1)  # база вернулась, бот ещё нет
    assert len(phone.texts) == 1
    await minutes(watch, clock, 3, bot_pass)
    assert len(phone.texts) == 2 and phone.texts[1].startswith("✅ Бот снова работает.")


async def test_hung_database_does_not_hold_the_watch(make, clock, phone, bot_pass, monkeypatch):
    await bot_pass()
    watch = make()
    await watch.check()

    class Hung:
        async def __aenter__(self):
            await asyncio.sleep(60)

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(watch_module, "REQUEST_LIMIT", 0.05)
    watch.session_factory = Hung
    await minutes(watch, clock, 11)
    assert "база данных не отвечает" in phone.texts[0]


@pytest.fixture
async def page():
    server = SimpleNamespace(status=200)

    async def handle(_):
        return web.Response(status=server.status)

    app = web.Application()
    app.router.add_get("/healthz", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    server.url = f"http://127.0.0.1:{runner.addresses[0][1]}/healthz"
    yield server
    await runner.cleanup()


async def test_page_failure_and_recovery(make, clock, phone, bot_pass, page):
    await bot_pass()
    watch = make(pages={"Mini App": page.url})
    await minutes(watch, clock, 2, bot_pass)
    page.status = 502
    await minutes(watch, clock, 5, bot_pass)
    page.status = 200
    await minutes(watch, clock, 1, bot_pass)
    assert phone.texts == []  # короткий сбой страницы
    page.status = 502
    await minutes(watch, clock, 15, bot_pass)
    page.status = 200
    await minutes(watch, clock, 2, bot_pass)
    [broken, fixed] = phone.texts
    assert broken.startswith("❗️ ВАЖНО\nMini App не работает") and "страница не открывается" in broken
    assert fixed.startswith("✅ Mini App снова работает.")


async def test_recipient_by_id_and_unknown_recipient(make, clock, phone, bot_pass, session_factory, caplog):
    await bot_pass()
    by_id, unknown = make(recipient="12345"), make(recipient="@synthetic_new")
    await minutes(by_id, clock, 11)
    assert phone.chats == [12345]
    clock.advance(minutes=1)
    await unknown.check()
    await minutes(unknown, clock, 1)
    assert len(phone.texts) == 1 and "должен нажать /start" in caplog.text
    assert "synthetic_new" not in caplog.text
    async with session_factory.begin() as session:
        session.add(TelegramUser(telegram_id=555, username="synthetic_new"))
    await minutes(unknown, clock, 1)
    assert phone.chats == [12345, 555]


async def test_blocked_bot_does_not_stop_the_queue(make, clock, phone, bot_pass, caplog):
    await bot_pass()
    watch = make()
    phone.status = 403
    await minutes(watch, clock, 11)
    assert watch.outbox == [] and "заблокировал" in caplog.text


async def test_test_message(make, clock, phone, bot_pass):
    await bot_pass()
    await send_test(make())
    await send_test(make(pages={"Mini App": "http://127.0.0.1:1/healthz"}))
    assert phone.texts == [
        "❗️ ВАЖНО\nЭто проверка оповещений.\nВсё работает.",
        "❗️ ВАЖНО\nЭто проверка оповещений.\nMini App: страница не открывается",
    ]
    with pytest.raises(ServiceNotReady, match="Получатель не найден"):
        await send_test(make(recipient="@synthetic_nobody"))


async def test_pages_come_from_settings(settings, session_factory):
    settings = settings.model_copy(update={
        "alert_telegram": "@Synthetic_Owner", "diary_url": "https://app.example.ru/",
        "admin_health_url": "http://admin:8000/healthz",
    })
    watch = make_watch(AsyncMock(), session_factory, settings)
    assert watch.pages == {"Mini App": "https://app.example.ru/healthz", "Админка": "http://admin:8000/healthz"}
    assert watch.recipient == "synthetic_owner"


async def test_without_recipient_the_process_waits(settings, monkeypatch, caplog):
    monkeypatch.setattr(watch_module, "get_settings", lambda: settings)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(main(), 0.2)
    assert "оповещения о сбоях выключены" in caplog.text
    with pytest.raises(ServiceNotReady, match="ALERT_TELEGRAM"):
        await main(test=True)


def test_alert_waits_longer_than_outage():
    assert service_state.OUTAGE_AFTER < watch_module.ALERT_AFTER
    assert watch_module._duration(timedelta(hours=2)) == "2 ч"


async def test_bot_api_request(settings, caplog):
    seen = []

    async def handle(request):
        seen.append((request.path, await request.json()))
        return web.json_response({"ok": False}, status=403)

    app = web.Application()
    app.router.add_post("/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    base = f"http://127.0.0.1:{runner.addresses[0][1]}/"
    api = BotApi(settings.model_copy(update={"bot_token": SecretStr("1:synthetic"), "telegram_api_base": base}))
    assert await api.call("sendMessage", chat_id=OWNER, text="Привет") == 403
    assert seen == [("/bot1:synthetic/sendMessage", {"chat_id": OWNER, "text": "Привет"})]
    await runner.cleanup()


async def test_token_is_not_logged(settings, session_factory, clock, caplog):
    api = BotApi(settings.model_copy(
        update={"bot_token": SecretStr("1:synthetic"), "telegram_api_base": "http://127.0.0.1:1"},
    ))
    watch = Watch(api, session_factory, clock, recipient="1", timezone="Europe/Moscow", pages={})
    watch.outbox = ["текст"]
    await watch.flush()
    assert watch.outbox == ["текст"] and "ClientConnectorError" in caplog.text
    assert "synthetic" not in caplog.text and "127.0.0.1" not in caplog.text


def test_default_address_is_telegram(settings):
    api = BotApi(settings.model_copy(update={"bot_token": SecretStr("1:synthetic")}))
    assert api.url == "https://api.telegram.org/bot1:synthetic"


async def backup_done(session_factory, at):
    async with session_factory.begin() as session:
        await session.execute(
            insert(ServiceState).values(id=1, last_backup_at=at)
            .on_conflict_do_update(index_elements=[ServiceState.id], set_={"last_backup_at": at})
        )


async def test_without_backups_the_watch_is_silent(make, clock, phone, bot_pass):
    await bot_pass()
    watch = make()
    clock.advance(days=3)
    await bot_pass()
    await minutes(watch, clock, 3, bot_pass)
    assert not any("опи" in text for text in phone.texts)


async def test_stale_backup_is_reported_once_and_then_the_new_one(make, clock, phone, bot_pass, session_factory):
    await backup_done(session_factory, clock.now())  # копия раньше первого прохода бота: строки ещё не было
    await bot_pass()
    clock.advance(hours=26)
    await bot_pass()
    watch = make()
    await watch.check()
    assert not any("копия" in text for text in phone.texts)
    phone.texts.clear()
    await minutes(watch, clock, 30, bot_pass)
    assert phone.texts == [
        "❗️ ВАЖНО\nРезервная копия базы давно не делалась.\nПоследняя удачная — 08.12 12:00 (MSK)."
    ]
    await backup_done(session_factory, clock.now())
    await minutes(watch, clock, 3, bot_pass)
    assert phone.texts[1:] == ["✅ Резервная копия снова сделана: 09.12 14:30 (MSK)."]


async def test_stale_backup_does_not_hide_a_bot_failure(make, clock, phone, bot_pass, session_factory):
    await bot_pass()
    await backup_done(session_factory, clock.now() - timedelta(days=2))
    watch = make()
    await minutes(watch, clock, 12)
    assert [text.split("\n")[1].split()[0] for text in phone.texts] == ["Резервная", "Бот"]
    await bot_pass()
    await minutes(watch, clock, 2, bot_pass)
    assert len(phone.texts) == 3 and phone.texts[2].startswith("✅ Бот снова работает.")


async def test_bot_passes_keep_the_backup_time(clock, bot_pass, session_factory):
    at = clock.now()
    await backup_done(session_factory, at)
    for failure in (None, "scheduler", None):
        clock.advance(minutes=1)
        await bot_pass(failure=failure)
    async with session_factory() as session:
        state = await session.get(ServiceState, 1)
    assert state.last_backup_at == at and state.last_ok_at == clock.now()
