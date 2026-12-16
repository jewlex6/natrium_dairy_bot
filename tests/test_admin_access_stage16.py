from datetime import UTC, datetime

from natrium.models import AccessPeriod, UserProfile
from natrium.services.users import TelegramIdentity, register_user
from tests.test_admin_web import KEY_RE, app, client, count, login


async def test_access_notice_describes_original_period_and_list_uses_current_status(
    client, session_factory, clock,
):
    clock.set(datetime(2026, 2, 20, 17, 23, 45, tzinfo=UTC))
    async with session_factory() as session:
        user, _ = await register_user(
            session, TelegramIdentity(telegram_id=2016, username="stage16"),
            now=clock.now(), default_timezone="America/New_York",
        )
        uid = user.id
        await session.commit()

    csrf = await login(client)
    card_url = f"/users/{uid}"
    card = (await client.get(card_url)).text
    grant_form = {"csrf_token": csrf, "request_key": KEY_RE.search(card).group(1), "return_to": "card"}
    grant = await client.post(f"{card_url}/access", data=grant_form)
    assert grant.status_code == 303
    ends_display = "20.03.2026 13:23:45 (America/New_York, UTC-0400)"
    page = (await client.get(grant.headers["location"])).text
    assert "Доступ выдан на 28 дн." in page
    assert "20.02.2026 12:23:45 (America/New_York, UTC-0500)" in page
    assert f"активен</span> до {ends_display}" in page
    assert "Программные дни идут по выданным чек-листам" in page
    assert "после закрытия 28-го дня" in page

    list_page = (await client.get("/users?access=active&q=stage16")).text
    assert f"активен</span> до {ends_display}" in list_page
    assert "Продлить на 28 дн." in list_page

    clock.set(datetime(2026, 3, 20, 17, 23, 45, tzinfo=UTC))
    csrf = await login(client)
    grant_form["csrf_token"] = csrf
    assert "Никого не нашли" in (await client.get("/users?access=active&q=stage16")).text
    expired = (await client.get("/users?access=expired&q=stage16")).text
    assert f"истёк</span> {ends_display}" in expired
    assert "Возобновить на 28 дн." in expired
    replay = await client.post(f"{card_url}/access", data=grant_form)
    assert "dup=1" in replay.headers["location"]
    historical = (await client.get(replay.headers["location"])).text
    assert "Результат исходной операции. Доступ выдан на 28 дн." in historical
    assert f"истёк</span> {ends_display}" in historical
    assert await count(session_factory, AccessPeriod) == 1

    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        profile.timezone = "Asia/Kolkata"
        await session.commit()
    local_after_change = "20.03.2026 22:53:45 (Asia/Kolkata, UTC+0530)"
    card = (await client.get(card_url)).text
    assert f"истёк</span> {local_after_change}" in card
    expired = (await client.get("/users?access=expired&q=stage16")).text
    renew_form = {
        "csrf_token": csrf, "request_key": KEY_RE.search(expired).group(1), "q": "stage16", "access": "expired",
    }
    renewal = await client.post(f"{card_url}/access", data=renew_form)
    assert renewal.headers["location"].startswith("/users?q=stage16&access=expired&page=1&done=")
    renewed = (await client.get(renewal.headers["location"])).text
    assert f"Период с {local_after_change} до 17.04.2026 22:53:45 (Asia/Kolkata, UTC+0530)" in renewed
    assert "Доступ возобновлён на 28 дн." in renewed
    assert await count(session_factory, AccessPeriod) == 2
