"""Демо-панель в админке: защита маршрутов и действия по HTTP."""

import httpx
from sqlalchemy import func, select

from natrium.admin.app import create_app
from natrium.models import Checklist, DemoState
from natrium.services.admins import create_admin
from tests.factories import give_access
from tests.demo_helpers import dworld, make_demo_user  # noqa: F401
from tests.test_admin_demo import make_client, mark_demo


async def setup_student(world, demo: bool = True) -> int:
    async with world.session_factory() as s:
        await create_admin(s, "anton", "correct horse battery")
        await s.commit()
    uid = await make_demo_user(world, is_demo=demo)
    async with world.session_factory() as s:  # профиль с демо-панелью есть только у учеников
        await give_access(s, uid, now=world.clock.now())
        await s.commit()
    return uid


async def n_checklists(world, uid: int) -> int:
    async with world.session_factory() as s:
        return await s.scalar(select(func.count()).select_from(Checklist).where(Checklist.user_id == uid))


async def test_demo_mode_off_gives_404_for_every_demo_route(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=False)
    async with client:
        for key in ("week_close", "next_day"):
            assert (await client.post(f"/users/{uid}/demo/{key}", data={"csrf_token": csrf})).status_code == 404
        assert (await client.get(f"/users/{uid}/demo")).status_code == 404
        assert "Состояние" not in (await client.get(f"/users/{uid}?section=demo", follow_redirects=True)).text
    assert await n_checklists(w, uid) == 0


async def test_student_without_flag_gives_404(dworld):
    w = dworld
    uid = await setup_student(w, demo=False)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        assert (await client.post(f"/users/{uid}/demo/week_close", data={"csrf_token": csrf})).status_code == 404
        assert "Демо-панель" not in (await client.get(f"/users/{uid}?section=demo", follow_redirects=True)).text
    assert await n_checklists(w, uid) == 0


async def test_csrf_and_login_are_required(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        assert (await client.post(f"/users/{uid}/demo/week_close", data={})).status_code == 403
        assert (await client.post(f"/users/{uid}/demo/week_close", data={"csrf_token": "bad"})).status_code == 403
    assert await n_checklists(w, uid) == 0
    app = create_app(settings=w.settings, session_factory=w.session_factory, clock=w.clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anon:
        r = await anon.get(f"/users/{uid}/demo")
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
        assert (await anon.post(f"/users/{uid}/demo/week_close", data={"csrf_token": "x"})).status_code == 401


async def test_panel_shows_scenarios_expectations_and_state(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        card = (await client.get(f"/users/{uid}?section=demo", follow_redirects=True)).text
        for title in ("Новый ученик", "Неделя готова к закрытию", "Истёкший доступ", "Конец 4-й недели",
                      "Следующий день"):
            assert f">{title}</button>" in card
        assert "Сбросить ученика и подготовить" in card and "Состояние" in card and "не подготовлен" in card
        assert "Отправьте боту /start" in card  # «что придёт в бот» под кнопкой
        page = await client.get(f"/users/{uid}/demo")
        assert page.status_code == 200 and "Следующий день" in page.text
        assert 'data-confirm="Сбросить' in card and 'action="/users/%d/demo/next_day"' % uid in card
        assert "data-confirm" not in card.split(f'/demo/next_day"')[1].split(">")[0]  # у «Следующего дня» нет confirm


async def test_scenario_and_next_day_over_http(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        r = await client.post(f"/users/{uid}/demo/week_close", data={"csrf_token": csrf})
        assert r.status_code == 303 and r.headers["location"].startswith(f"/users/{uid}?demo_done=")
        assert r.headers["location"].endswith("#section")
        assert await n_checklists(w, uid) == 14
        async with w.session_factory() as s:
            state = await s.get(DemoState, uid)
        assert state.scenario == "week_close" and state.prepared_at is not None
        card = (await client.get(r.headers["location"].split("#")[0], follow_redirects=True)).text
        assert "Подготовлен сценарий" in card and "Неделя готова к закрытию, подготовлен" in card and "неделя 2, день 7" in card
        r = await client.post(f"/users/{uid}/demo/next_day", data={"csrf_token": csrf})
        assert r.status_code == 303
        again = await client.post(f"/users/{uid}/demo/next_day", data={"csrf_token": csrf})
        assert "%D1%83%D0%B6%D0%B5" in again.headers["location"]  # «уже запрошен»
        card = (await client.get(f"/users/{uid}?section=demo", follow_redirects=True)).text
        assert "придёт при ближайшем тике" in card
        # повторная подготовка повторяет то же состояние и снимает запрос
        await client.post(f"/users/{uid}/demo/week_close", data={"csrf_token": csrf})
        assert await n_checklists(w, uid) == 14
        async with w.session_factory() as s:
            assert (await s.get(DemoState, uid)).next_day_requested_at is None


async def test_next_day_before_onboarding_is_a_notice_not_an_error(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        await client.post(f"/users/{uid}/demo/new_student", data={"csrf_token": csrf})
        r = await client.post(f"/users/{uid}/demo/next_day", data={"csrf_token": csrf})
        assert r.status_code == 303
        assert "Онбординг не завершён" in (await client.get(r.headers["location"].split("#")[0], follow_redirects=True)).text
