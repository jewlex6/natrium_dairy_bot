"""Админка «Пользователи» по HTTP: вкладки, выдача и снятие доступа, срок, права, контакт, фрагменты и ссылки."""

from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select, update

from natrium.models import AccessPeriod, AdminUser, BotOutbox
from natrium.services.access import access_end
from natrium.services.admin_contact import get_admin_contact
from tests.test_admin_web import app, client, count, login  # noqa: F401
from tests.test_progression import play, setup

TZ = "Europe/Moscow"


def params(response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}


async def periods(session_factory):
    async with session_factory() as s:
        return list((await s.scalars(select(AccessPeriod).order_by(AccessPeriod.id))).all())


async def test_make_student_term_remove_and_return(world, client, session_factory):
    uid = await setup(world, None, access_days=None)
    today = world.clock.now().astimezone(ZoneInfo(TZ)).date()
    csrf = await login(client)
    page = (await client.get("/users")).text
    assert "Сделать учеником" in page and 'class="lv-row pp-row"' in page
    form = {"csrf_token": csrf, "mode": "forever", "tab": "users"}
    first = await client.post(f"/users/{uid}/student", data=form)
    assert params(first) == {"done": "student", "who": str(uid)}
    note = (await client.get(first.headers["location"])).text
    assert "теперь ученик" in note and f'href="/users/{uid}"' in note
    assert params(await client.post(f"/users/{uid}/student", data=form))["done"] == "already"  # повтор безопасен
    assert len(await periods(session_factory)) == 1

    last_day = today + timedelta(days=30)
    changed = await client.post(
        f"/users/{uid}/term", data={"csrf_token": csrf, "mode": "date", "until": last_day.isoformat(), "from_profile": 1})
    assert changed.headers["location"] == f"/users/{uid}?done=term"  # из профиля — обратно в профиль
    (period,) = await periods(session_factory)
    assert period.ends_at == access_end(last_day, TZ)
    opened = (await client.get(changed.headers["location"])).text
    assert "Срок доступа изменён" in opened and "Ученик с " in opened and f'data-until="{last_day.isoformat()}"' in opened

    removed = await client.post(f"/users/{uid}/remove", data={"csrf_token": csrf, "tab": "students"})
    assert params(removed) == {"tab": "students", "done": "removed", "who": str(uid)}
    again = await client.post(f"/users/{uid}/remove", data={"csrf_token": csrf, "tab": "students"})
    assert params(again)["done"] == "gone"
    assert "Сделать учеником" in (await client.get("/users")).text  # убранный вручную — снова во вкладке «Пользователи»
    assert uid not in [p.user_id for p in await periods(session_factory) if p.removed_at is None]

    await client.post(f"/users/{uid}/student", data=form)
    assert len(await periods(session_factory)) == 2
    async with session_factory() as s:
        assert (await s.scalars(select(BotOutbox).where(BotOutbox.kind == "access"))).all()


async def test_term_errors_reopen_dialog_and_change_nothing(world, client, session_factory):
    uid = await setup(world, None, access_days=None)
    csrf = await login(client)
    yesterday = date.fromordinal(world.clock.now().date().toordinal() - 1).isoformat()
    for until, message in (
        ("", "Укажи дату"), ("31.12.2030", "Укажи дату"), (yesterday, "уже прошла"), ("2999-01-01", "Слишком далёкая"),
    ):
        r = await client.post(f"/users/{uid}/student", data={"csrf_token": csrf, "mode": "date", "until": until})
        assert params(r)["form"] == str(uid) and message in params(r)["error"], until
        page = (await client.get(r.headers["location"])).text
        assert message in page and "<dialog" in page and " open data-open" in page
    assert await periods(session_factory) == []
    r = await client.post(f"/users/{uid}/term", data={"csrf_token": csrf, "mode": "forever"})
    assert "не ученик" in params(r)["error"]
    for path in ("student", "term", "remove"):
        assert (await client.post(f"/users/987654/{path}", data={"csrf_token": csrf})).status_code == 404


async def test_date_term_today_is_allowed_and_expired_tab_returns_student(world, client, session_factory):
    uid = await setup(world, None, access_days=None)
    csrf = await login(client)
    today = world.clock.now().astimezone(ZoneInfo(TZ)).date()
    r = await client.post(f"/users/{uid}/student",
                          data={"csrf_token": csrf, "mode": "date", "until": today.isoformat()})
    assert params(r)["done"] == "student"
    world.clock.advance(days=2)
    csrf = await login(client)
    page = (await client.get("/users?tab=expired")).text
    assert "доступ закончился" in page and "Вернуть в ученики" in page and f'href="/users/{uid}">Профиль</a>' in page
    fragment = (await client.get(f"/users/{uid}")).text
    assert f'href="/users?tab=expired#user-{uid}">← Истёк доступ</a>' in fragment
    assert "Доступ закончился" in fragment and "Вернуть в ученики" in fragment and "Убрать из учеников" not in fragment
    # на паузе неделя не «идёт», а в карточках уровней названа по номеру
    assert "на паузе</span>" in fragment and "идёт" not in fragment
    assert "Неделя 1: <strong>" in fragment and "На этой неделе" not in fragment
    back = await client.post(f"/users/{uid}/student", data={"csrf_token": csrf, "mode": "forever", "tab": "expired"})
    assert params(back)["done"] == "student"
    assert len(await periods(session_factory)) == 2


async def test_read_only_role_sees_but_cannot_change(world, client, session_factory):
    uid = await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        await s.execute(update(AdminUser).values(role="support"))
        await s.commit()
    page = (await client.get(f"/users/{uid}?section=more")).text + (await client.get("/users?tab=students")).text
    for gone in ("Убрать из учеников", "Изменить срок", 'id="pp-term"', 'action="/users/contact"', "Пометить как демо",
                 'class="pp-trainer"'):
        assert gone not in page, gone
    assert "readonly" in page and "Telegram ID" in page
    posts = [(f"/users/{uid}/{name}", {}) for name in ("student", "term", "remove", "trainer", "demo-flag")]
    for path, data in posts + [("/users/contact", {"contact": "natrium"})]:
        assert (await client.post(path, data={"csrf_token": csrf, **data})).status_code == 403, path
    assert len(await periods(session_factory)) == 1


async def test_csrf_and_login_on_new_routes(world, client, session_factory):
    uid = await setup(world, None)
    paths = [f"/users/{uid}/{name}" for name in ("student", "term", "remove")] + ["/users/contact"]
    for path in paths:
        assert (await client.post(path, data={"csrf_token": "x"})).status_code == 401, path
    assert (await client.get(f"/users/{uid}/profile")).status_code == 303
    await login(client)
    for path in paths:
        assert (await client.post(path, data={"csrf_token": "bad"})).status_code == 403, path
    (period,) = await periods(session_factory)
    assert period.removed_at is None


async def test_contact_saved_validated_and_kept_on_error(client, session_factory):
    csrf = await login(client)
    page = (await client.get("/users")).text
    assert "Контакт не задан" in page and "Кому писать за доступом" in page
    ok = await client.post("/users/contact", data={"csrf_token": csrf, "contact": "https://t.me/natrium_admin"})
    assert params(ok) == {"done": "contact"}
    page = (await client.get(ok.headers["location"])).text
    assert "Контакт сохранён" in page and 'value="@natrium_admin"' in page and "Контакт не задан" not in page
    assert "<strong data-sample-contact>@natrium_admin</strong>" in page
    bad = await client.post("/users/contact", data={"csrf_token": csrf, "contact": "не имя <b>"})
    assert bad.status_code == 422 and "Некорректный username" in bad.text
    assert 'value="не имя &lt;b&gt;"' in bad.text
    async with session_factory() as s:
        assert await get_admin_contact(s) == "natrium_admin"


async def test_profile_fragment_sections_and_person_links(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 3})
    await login(client)
    whole = (await client.get(f"/users/{uid}?q=anya")).text
    assert "<html" in whole and "pp-hero" in whole and 'class="lv-list pp-list"' not in whole  # отдельный экран
    assert f'href="/users?tab=students&amp;q=anya#user-{uid}">← Ученики</a>' in whole  # назад — к той же строке
    assert f'href="/users/{uid}?q=anya&amp;section=points"' in whole
    lost = (await client.get(f"/users/{uid}?q=nobody")).text  # человек не подходит под поиск: назад без него
    assert f'href="/users?tab=students#user-{uid}">← Ученики</a>' in lost
    for section, marker in (("weeks", "Заполнено дней"), ("tasks", "Сейчас"), ("checklists", "pp-legend"),
                            ("points", "Начисления"), ("surveys", "Ответов на опрос пока нет."), ("more", "История доступа")):
        part = (await client.get(f"/users/{uid}/profile?section={section}")).text
        assert marker in part and "pp-hero" not in part and "<html" not in part, section
    page = (await client.get(f"/users/{uid}?section=points")).text
    assert 'id="points"' in page and 'data-section="points" aria-current="page"' in page
    assert (await client.get("/users/987654")).status_code == 404
    assert (await client.get("/users/987654/profile")).status_code == 404


async def test_person_without_profile_links_to_row(world, client):
    uid = await setup(world, None, access_days=None)
    await login(client)
    link = await client.get(f"/users/{uid}")
    assert link.status_code == 303 and link.headers["location"] == f"/users#user-{uid}"
    assert (await client.get(f"/users/{uid}/profile")).status_code == 404
