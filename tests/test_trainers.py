"""Тренеры: назначение, опознание по диалогу, уведомления о пройденном этапе, контакт, админка и опросы."""

import re
from datetime import timedelta

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage, SendPhoto
from sqlalchemy import select

from natrium.admin.app import create_app
from natrium.bot.screens import access_status_text
from natrium.models import (
    AdminAuditEvent, Survey, SurveyAnswer, TelegramUser, Trainer, TrainerNotification,
)
from natrium.services.access import get_access_status
from tests.factories import renew_access
from natrium.services.admins import create_admin
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.survey import done_text
from natrium.services.trainers import (
    TrainerError, assign_trainer, enqueue_notification, normalize_username, resolve_trainer,
)
from natrium.services.users import TelegramIdentity, register_user
from tests.factories import create_user, db_all, msk
from tests.telegram import command_update, forbidden, net_error, retry_after, text_update, tg_user
from tests.test_progression import setup
from tests.test_stage_survey import play_stage

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
TRAINER_TG = 555
SCREEN = "Ты подключён как тренер"
STAGE_DONE = "пройден</b>"


@pytest.mark.parametrize("value", ["@Coach_1", "coach_1", "https://t.me/Coach_1", "t.me/coach_1", " coach_1 "])
def test_username_is_normalized(value):
    assert normalize_username(value) == "coach_1"


@pytest.mark.parametrize("value", ["", "@abc", "1coach", "тренер", "coach name", "https://example.com/coach", "a" * 33])
def test_bad_username_is_rejected(value):
    with pytest.raises(TrainerError, match="Некорректный username"):
        normalize_username(value)


# --- помощники ------------------------------------------------------------------------------------------------

async def admin_id(world) -> int:
    async with world.session_factory() as s:
        admin = await create_admin(s, "boss", PASSWORD)
        await s.commit()
        return admin.id


async def assign(world, user_id: int, username: str, actor: int) -> None:
    async with world.session_factory() as s:
        await assign_trainer(s, user_id, username, actor_id=actor, now=world.clock.now())
        await s.commit()


async def write(world, telegram_id: int = TRAINER_TG, username: str | None = "coach_one", text: str = "привет"):
    user = tg_user(telegram_id, username=username, first_name="Тренер")
    update = command_update(text, user) if text.startswith("/") else text_update(text, user)
    await world.dp.feed_update(world.bot, update)


def to_trainer(world, chat_id: int = TRAINER_TG) -> list[str]:
    return [c.text for c in world.sends(chat_id)]


def stage_messages(world, chat_id: int = TRAINER_TG) -> list[str]:
    return [t for t in to_trainer(world, chat_id) if STAGE_DONE in t]


async def queue(world, user_id: int, key: str = "t:1", body: str = "уведомление") -> None:
    async with world.session_factory() as s:
        trainer_id = await s.scalar(select(TelegramUser.trainer_id).where(TelegramUser.id == user_id))
        await enqueue_notification(s, trainer_id=trainer_id, user_id=user_id, kind="test", ref_key=key, body=body,
                                   not_before=world.clock.now())
        await s.commit()


async def one(world, model):
    rows = await db_all(world, model)
    assert len(rows) == 1
    return rows[0]


# --- назначение -----------------------------------------------------------------------------------------------

async def test_assign_change_unassign_and_audit(world):
    uid = await create_user(world)
    actor = await admin_id(world)
    await assign(world, uid, "@Coach_One", actor)
    await assign(world, uid, "coach_one", actor)  # без изменения значения аудита нет
    await queue(world, uid)
    await assign(world, uid, "coach_two", actor)
    trainers = {t.username: t.id for t in await db_all(world, Trainer)}
    assert set(trainers) == {"coach_one", "coach_two"}
    assert (await one(world, TrainerNotification)).trainer_id == trainers["coach_two"]
    await assign(world, uid, "", actor)
    assert await db_all(world, TrainerNotification) == []
    assert (await one(world, TelegramUser)).trainer_id is None
    actions = [a.action for a in sorted(await db_all(world, AdminAuditEvent), key=lambda a: a.id)
               if a.action.startswith("trainer.")]
    assert actions == ["trainer.assign", "trainer.assign", "trainer.unassign"]


async def test_known_single_dialog_links_at_once_and_student_may_be_own_trainer(world):
    uid = await create_user(world)  # username anya_test
    await assign(world, uid, "ANYA_test", await admin_id(world))
    trainer = await one(world, Trainer)
    assert trainer.telegram_id == 777 and trainer.linked_at is not None


async def test_identity_is_telegram_id_after_linking_and_rename_follows(world):
    uid = await create_user(world)
    actor = await admin_id(world)
    await assign(world, uid, "coach_one", actor)
    await write(world)
    assert (await one(world, Trainer)).telegram_id == TRAINER_TG

    await write(world, telegram_id=666, username="Coach_One", text="/start")  # чужой со старым username
    assert not any(SCREEN in t for t in to_trainer(world, 666))

    await write(world, username="Coach_New")
    assert (await one(world, Trainer)).username == "coach_new"
    await write(world, username=None)
    assert (await one(world, Trainer)).username == "coach_new"

    other = await create_user(world, telegram_id=888)
    await assign(world, other, "busy_name", actor)
    await write(world, telegram_id=999, username="busy_name")
    await write(world, username="busy_name")  # занято другим тренером: остаётся прежний
    async with world.session_factory() as s:
        trainer = await resolve_trainer(s, TRAINER_TG, "busy_name", now=world.clock.now())
        assert trainer.username == "coach_new"


# --- уведомления ----------------------------------------------------------------------------------------------

async def test_new_username_entered_before_trainer_writes_is_merged(world):
    actor = await admin_id(world)
    first, second = await create_user(world, telegram_id=100), await create_user(world, telegram_id=101)
    await assign(world, first, "coach_one", actor)
    await write(world)
    await assign(world, second, "coach_new", actor)  # тренер сменил username, но боту ещё не писал
    await queue(world, second)
    assert "уведомление" not in to_trainer(world)
    await write(world, username="coach_new")
    trainer = await one(world, Trainer)
    assert (trainer.username, trainer.telegram_id) == ("coach_new", TRAINER_TG)
    assert to_trainer(world).count("уведомление") == 1
    students = {u.id: u.trainer_id for u in await db_all(world, TelegramUser)}
    assert students[first] == students[second] == trainer.id


async def test_stage_before_dialog_waits_and_arrives_exactly_once(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await assign(world, uid, "coach_one", await admin_id(world))
    await play_stage(world, uid)
    note = await one(world, TrainerNotification)
    assert note.state == "pending" and note.ref_key == f"stage:{uid}:1"
    assert stage_messages(world) == []

    world.clock.advance(days=30)  # ждёт без срока
    await world.tick()
    await write(world)
    await write(world)
    await world.tick()
    await world.tick()
    [body] = stage_messages(world)
    assert "Этап 1 «Фундамент»" in body and "(@anya_test)" in body and "из 28" in body
    assert "Доступ" in body
    assert (await one(world, TrainerNotification)).state == "sent"


async def test_stage_reaches_trainer_with_existing_dialog_by_scheduler(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await write(world)  # ещё не тренер
    await assign(world, uid, "coach_one", await admin_id(world))
    assert (await one(world, Trainer)).telegram_id == TRAINER_TG
    await play_stage(world, uid)
    await world.tick()
    assert len(stage_messages(world)) == 1


async def test_no_trainer_no_notification(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play_stage(world, uid)
    assert await db_all(world, TrainerNotification) == []
    assert world.rec.sent(SendPhoto)


@pytest.mark.parametrize("error", [
    forbidden(), TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message="Bad Request: chat not found"),
])
async def test_unreachable_trainer_gets_message_after_writing(world, error):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await assign(world, uid, "coach_one", await admin_id(world))
    await write(world)
    await queue(world, uid)
    world.rec.fail_next(SendMessage, error)
    await world.scheduler._trainers()
    assert (await one(world, TrainerNotification)).state == "pending"
    assert (await one(world, Trainer)).blocked_at is not None
    calls = len(world.sends(TRAINER_TG))
    await world.scheduler._trainers()
    assert len(world.sends(TRAINER_TG)) == calls

    await write(world)
    assert (await one(world, Trainer)).blocked_at is None
    assert (await one(world, TrainerNotification)).state == "sent"
    assert to_trainer(world)[-1] == "уведомление"


async def test_retry_after_pauses_trainer_and_uncertain_is_not_repeated(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    await assign(world, uid, "coach_one", await admin_id(world))
    await write(world)
    await queue(world, uid, "t:1", "первое")
    await queue(world, uid, "t:2", "второе")
    start = len(world.sends(TRAINER_TG))
    world.rec.fail_next(SendMessage, retry_after(30))
    await world.scheduler._trainers()
    assert to_trainer(world)[start:] == ["первое"]  # одна неудачная попытка, второе ждёт
    notes = sorted(await db_all(world, TrainerNotification), key=lambda n: n.id)
    assert [n.state for n in notes] == ["pending", "pending"]
    assert notes[0].not_before == world.clock.now() + timedelta(seconds=30)

    world.clock.advance(seconds=31)
    world.rec.fail_next(SendMessage, net_error())
    await world.scheduler._trainers()
    await world.scheduler._trainers()
    notes = sorted(await db_all(world, TrainerNotification), key=lambda n: n.id)
    assert [n.state for n in notes] == ["uncertain", "sent"]
    assert to_trainer(world)[start:] == ["первое", "первое", "второе"]


async def test_recover_marks_sending_as_uncertain(world):
    uid = await create_user(world)
    await assign(world, uid, "coach_one", await admin_id(world))
    await queue(world, uid)
    async with world.session_factory() as s:
        (await s.scalar(select(TrainerNotification))).state = "sending"
        await s.commit()
    await world.new_scheduler().recover()
    assert (await one(world, TrainerNotification)).state == "uncertain"


async def test_student_data_reset_removes_notifications(world):
    uid = await create_user(world)
    await assign(world, uid, "coach_one", await admin_id(world))
    await queue(world, uid)
    async with world.session_factory() as s:
        token = await request_deletion(s, uid, world.clock)
        assert await resolve_deletion(s, uid, token, world.clock, confirm=True, default_timezone="Europe/Moscow")
        await s.commit()
    assert await db_all(world, TrainerNotification) == []
    assert (await one(world, Trainer)).username == "coach_one"


# --- экран тренера и /start -----------------------------------------------------------------------------------

async def test_trainer_without_access_sees_screen_on_any_message_with_own_students_only(world):
    uid = await create_user(world)
    await create_user(world, telegram_id=888)
    actor = await admin_id(world)
    await assign(world, uid, "coach_one", actor)
    async with world.session_factory() as s:
        (await s.get(TelegramUser, uid)).first_name = "<Аня & Ко>"
        await s.commit()
    for text in ("/start", "привет", "/checklist"):
        await write(world, text=text)
    screens = to_trainer(world)
    assert len(screens) == 3 and all(SCREEN in t and "Учеников: 1" in t for t in screens)
    assert "&lt;Аня &amp; Ко&gt;" in screens[0] and "неделя 1" in screens[0]
    assert "Доступ" not in screens[0]


async def test_trainer_screen_is_limited(world):
    actor = await admin_id(world)
    async with world.session_factory() as s:
        ids = []
        for n in range(35):
            user, _ = await register_user(
                s, TelegramIdentity(telegram_id=10_000 + n, first_name="<" * 64, last_name=">" * 64),
                now=world.clock.now(), default_timezone="Europe/Moscow")
            ids.append(user.id)
        await s.commit()
    for uid in ids:
        await assign(world, uid, "coach_one", actor)
    await write(world)
    [screen] = to_trainer(world)
    assert len(screen) <= 4096 and "Учеников: 35" in screen
    shown = screen.count("• ")
    assert 0 < shown <= 30 and f"…и ещё {35 - shown}" in screen


async def test_trainer_with_access_gets_both_screens_and_keeps_student_commands(world):
    uid = await create_user(world)  # тренер сам себе ученик
    await assign(world, uid, "anya_test", await admin_id(world))
    await queue(world, uid)
    await write(world, telegram_id=777, username="anya_test", text="/start")
    texts = to_trainer(world, 777)
    assert SCREEN in texts[0] and "Открой «Натриум»" in texts[1] and texts[2] == "уведомление"

    await queue(world, uid, "t:2", "новое")
    await write(world, telegram_id=777, username="anya_test", text="/settings")
    added = to_trainer(world, 777)[3:]
    assert added[0] == "новое" and len(added) == 2 and SCREEN not in added[1]


async def test_client_start_is_unchanged(world):
    uid = await create_user(world)
    await assign(world, uid, "coach_one", await admin_id(world))
    await write(world, telegram_id=777, username="anya_test", text="/start")
    assert to_trainer(world, 777) == ["Открой «Натриум» кнопкой ниже. Чек-лист можно открыть командой /checklist."]


# --- кому писать: тренер или администратор ------------------------------------------------------------------------------------

async def test_access_contact_is_admin_and_survey_prefers_trainer(world):
    uid = await create_user(world, access_days=None, levels={}, onboarded=False)
    actor = await admin_id(world)

    async def texts(settings):
        async with world.session_factory() as s:
            status = await get_access_status(s, uid, now=world.clock.now())
            return (await access_status_text(s, status, settings),
                    await done_text(s, uid, {}, world.clock.now(), settings))

    access, survey = await texts(world.settings)
    assert "напиши @natrium_test" in access and "напиши @natrium_test" in survey
    await assign(world, uid, "coach_one", actor)
    for settings in (world.settings, world.settings.model_copy(update={"support_contact": None})):
        access, survey = await texts(settings)
        assert "coach_one" not in access  # за доступом всегда пишут администратору
        assert "Твой тренер на связи: напиши @coach_one." in survey and "@natrium_test" not in survey
    await assign(world, uid, "", actor)
    access, survey = await texts(world.settings.model_copy(update={"support_contact": None}))
    assert "напиши администратору программы" in access and "напиши администратору программы" in survey


# --- админка --------------------------------------------------------------------------------------------------

@pytest.fixture
async def web(world):
    async with world.session_factory() as s:
        await create_admin(s, "boss", PASSWORD)
        await create_admin(s, "helper", PASSWORD, role="support")
        await s.commit()
    app = create_app(settings=world.settings, session_factory=world.session_factory, clock=world.clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        yield client


async def login(client, username: str = "boss") -> str:
    token = CSRF_RE.search((await client.get("/login")).text).group(1)
    r = await client.post("/login", data={"username": username, "password": PASSWORD, "csrf_token": token,
                                          "next": "/users"})
    assert r.status_code == 303
    return CSRF_RE.search((await client.get("/users")).text).group(1)


async def more(client, uid: int) -> str:
    """Раздел профиля «Ещё»: тренер и сведения."""
    return (await client.get(f"/users/{uid}/profile?section=more")).text


async def test_admin_assigns_and_removes_trainer(world, web):
    uid = await create_user(world)
    csrf = await login(web)
    url = f"/users/{uid}/trainer"
    assert (await web.post(url, data={"username": "coach_one", "csrf_token": "bad"})).status_code == 403
    assert await db_all(world, Trainer) == []

    r = await web.post(url, data={"username": "@Coach_One", "csrf_token": csrf, "q": "anya", "page": "1"})
    assert r.status_code == 303 and r.headers["location"] == f"/users/{uid}?trainer=set&q=anya#section"
    card = (await web.get(r.headers["location"], follow_redirects=True)).text
    assert "Тренер сохранён." in card and "@coach_one" in card and "сообщений боту ещё не было" in card
    await queue(world, uid)
    assert "об этом ученике: 1" in await more(web, uid)

    await write(world)
    assert "диалог с ботом есть" in await more(web, uid)
    async with world.session_factory() as s:
        (await s.scalar(select(Trainer))).blocked_at = world.clock.now()
        await s.commit()
    assert "бот у тренера заблокирован" in await more(web, uid)

    listing = (await web.get("/users")).text  # тренер не ученик: он на вкладке «Пользователи» с меткой
    assert "@coach_one" in listing and '<span class="badge">тренер</span>' in listing

    r = await web.post(url, data={"username": "x", "csrf_token": csrf})
    assert "error=" in r.headers["location"]
    assert "Некорректный username" in (await web.get(r.headers["location"], follow_redirects=True)).text
    r = await web.post(url, data={"remove": "1", "username": "coach_one", "csrf_token": csrf})
    assert "trainer=removed" in r.headers["location"]
    assert "Тренер не назначен." in await more(web, uid)
    assert (await web.post("/users/999999/trainer", data={"csrf_token": csrf})).status_code == 404


async def test_support_sees_trainer_without_form(world, web):
    uid = await create_user(world)
    csrf = await login(web, "helper")
    card = await more(web, uid)
    assert 'id="trainer"' in card and f'action="/users/{uid}/trainer"' not in card
    r = await web.post(f"/users/{uid}/trainer", data={"username": "coach_one", "csrf_token": csrf})
    assert r.status_code == 403


@pytest.mark.parametrize("answers", [
    {}, {"mood": "ok", "hardest": "sleep"}, {"mood": "ok", "hardest": "sleep", "coach": "yes", "renew": "no"},
])
async def test_surveys_show_every_question(world, web, answers):
    uid = await create_user(world)
    done = len(answers) == 4
    async with world.session_factory() as s:
        survey = Survey(user_id=uid, stage=1, status="completed" if done else "open",
                        completed_at=world.clock.now() if done else None)
        s.add(survey)
        await s.flush()
        s.add_all(SurveyAnswer(survey_id=survey.id, user_id=uid, question_key=k, answer=v,
                               answered_at=world.clock.now()) for k, v in answers.items())
        await s.commit()
    await login(web)
    for url in ("/surveys", f"/users/{uid}/profile?section=surveys"):
        page = (await web.get(url)).text
        assert page.count("нет ответа") == 4 - len(answers)
        assert ('не завершён</span>' in page or "не завершён ·" in page) is not done
        assert (f"ответов {len(answers)} из 4" in page) is not done
        if answers:
            assert "Нормально" in page and "😴 Сон" in page
