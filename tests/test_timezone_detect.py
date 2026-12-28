import zoneinfo
from datetime import UTC, datetime
from pathlib import Path

import pytest

from natrium.models import UserProfile
from natrium.services.timezone_detect import OLD_ZONES, check_device_zone, iana_zones
from tests.factories import create_user
from tests.factories import HABITS, authorization, habit_client, open_page
from tests.test_onboarding import profile


async def test_settings_timezone_validation_preserves_program_history(world, tmp_path, monkeypatch):
    uid = await create_user(world)
    before = await profile(world, uid)
    async with world.session_factory.begin() as session:
        saved = await session.get(UserProfile, uid)
        saved.timezone_request = "x" * 32
        saved.awaiting_input = "settings:timezone"
        saved.prompt_message_id = 123
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, headers, "settings")
        [field] = [card["field"] for card in data["cards"] if card.get("field", {}).get("type") == "timezone"]
        body = {"action": field["action"], "value": "Mars/Olympus"}
        assert (await client.post(HABITS, json=body, headers=headers)).status_code == 422
        assert (await profile(world, uid)).timezone == before.timezone
        assert (await client.post(HABITS, json={**body, "value": "Asia/Kathmandu"}, headers=headers)).status_code == 200
        assert (await client.post(HABITS, json={**body, "value": "UTC"}, headers=headers)).status_code == 409
    saved = await profile(world, uid)
    assert saved.timezone == "Asia/Kathmandu"
    assert saved.program_start_date == before.program_start_date
    assert saved.onboarding_completed_at == before.onboarding_completed_at
    assert saved.awaiting_input is saved.timezone_request is saved.prompt_message_id is None


def test_old_zone_names_are_tzdata_links():
    source = next((path for root in zoneinfo.TZPATH if (path := Path(root, "tzdata.zi")).is_file()), None)
    assert source, "нет tzdata.zi: пары старых имён не с чем сверить"
    links = {line.split()[2]: line.split()[1] for line in source.read_text().splitlines() if line.startswith("L ")}
    assert {name: links.get(name) for name in OLD_ZONES} == OLD_ZONES
    assert set(OLD_ZONES.values()) <= iana_zones()


@pytest.mark.parametrize(("old", "current", "offset"), [
    ("Europe/Kiev", "Europe/Kyiv", -180), ("Asia/Calcutta", "Asia/Kolkata", -330),
    ("Asia/Saigon", "Asia/Ho_Chi_Minh", -420), ("America/Buenos_Aires", "America/Argentina/Buenos_Aires", 180),
])
def test_device_zone_with_old_name_becomes_current(old, current, offset):
    assert check_device_zone(old, offset, datetime(2026, 7, 1, tzinfo=UTC)) == current
    with pytest.raises(ValueError):
        check_device_zone(old, offset + 60, datetime(2026, 7, 1, tzinfo=UTC))


async def test_old_zone_name_is_saved_as_current(world, tmp_path, monkeypatch):
    uid = await create_user(world)
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, headers, "settings")
        [view] = [card["view"] for card in data["cards"] if card.get("view", {}).get("type") == "timezone"]
        assert view["aliases"]["Europe/Kiev"] == "Europe/Kyiv"
        assert "Europe/Kiev" not in view["field"]["options"]
        response = await client.post(HABITS, json={"action": view["field"]["action"], "value": "Europe/Kiev"}, headers=headers)
        assert response.status_code == 200, response.text
        stale = await client.post(HABITS, json={"action": view["field"]["action"], "value": "UTC"}, headers=headers)
        assert stale.status_code == 409
        assert "explain" not in stale.json()
    assert (await profile(world, uid)).timezone == "Europe/Kyiv"
