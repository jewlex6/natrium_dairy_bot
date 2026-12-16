from natrium.models import UserProfile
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
