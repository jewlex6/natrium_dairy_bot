import asyncio
from collections import Counter
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from natrium.models import AdminAiCall
from natrium.services import admin_ai, diary_ai
from tests.test_diary_ai import _chicken, _response


async def _read_calls(session_factory):
    await asyncio.gather(*admin_ai._pending_writes)
    async with session_factory() as session:
        return list((await session.scalars(select(AdminAiCall).order_by(AdminAiCall.id))).all())


@pytest.mark.parametrize("failure", [None, diary_ai.ProviderTimeout(diary_ai.UNAVAILABLE)])
async def test_transcription_addition_and_timeout_have_separate_rows(
    session_factory, settings, monkeypatch, failure,
):
    settings = settings.model_copy(update={"openai_api_key": SecretStr("fake-key")})
    before = datetime.now(UTC).date()
    monkeypatch.setattr(diary_ai, "clean_voice", AsyncMock(return_value=b"synthetic"))
    outcomes = [{"text": "Вымышленная расшифровка"}, failure or _response(_chicken())]
    provider = AsyncMock(side_effect=outcomes)
    monkeypatch.setattr(diary_ai, "_post", provider)
    assert await diary_ai.transcribe(settings, b"synthetic") == "Вымышленная расшифровка"
    if failure is None:
        await diary_ai.analyze_addition(settings, "Вымышленное описание")
    else:
        with pytest.raises(RuntimeError, match=diary_ai.UNAVAILABLE):
            await diary_ai.analyze_addition(settings, "Вымышленное описание")
    assert provider.await_count == 2
    rows = await _read_calls(session_factory)
    assert {(row.kind, row.state, row.model) for row in rows} == {
        ("transcription", "succeeded", settings.openai_transcribe_model),
        ("addition", "timeout" if failure else "succeeded", settings.openai_model),
    }
    assert all(before <= row.day <= datetime.now(UTC).date() and row.cost_usd is None for row in rows)



async def test_legacy_recognition_telemetry_only_keeps_technical_outcomes(session_factory, settings, monkeypatch):
    settings = settings.model_copy(update={"openai_api_key": SecretStr("fake-key")})
    refusal = {"status": "completed", "output": [{
        "type": "message", "content": [{"type": "refusal", "refusal": "synthetic private provider data"}],
    }]}
    provider = AsyncMock(side_effect=[_response(_chicken()), refusal])
    monkeypatch.setattr(diary_ai, "_post", provider)
    await diary_ai.analyze(settings, text="synthetic description")
    with pytest.raises(ValueError) as captured:
        await diary_ai.analyze(settings, text="other synthetic description")
    assert "synthetic private provider data" not in str(captured.value)
    calls = await _read_calls(session_factory)
    assert Counter((row.kind, row.state, row.model, row.cost_usd) for row in calls) == Counter([
        ("recognition", "succeeded", settings.openai_model, None),
        ("recognition", "refused", settings.openai_model, None),
    ])
    assert set(AdminAiCall.__table__.c.keys()) == {"id", "day", "kind", "state", "model", "cost_usd"}


async def test_legacy_recognition_survives_telemetry_failure(session_factory, settings, monkeypatch, caplog):
    settings = settings.model_copy(update={"openai_api_key": SecretStr("fake-key")})
    provider = AsyncMock(return_value=_response(_chicken()))
    write = AsyncMock(side_effect=RuntimeError("synthetic private DB detail"))
    monkeypatch.setattr(diary_ai, "_post", provider)
    monkeypatch.setattr(admin_ai, "_save", write)
    assert (await diary_ai.analyze(settings, text="synthetic description"))["items"]
    assert await _read_calls(session_factory) == []
    provider.assert_awaited_once()
    write.assert_awaited_once()
    assert "synthetic private DB detail" not in caplog.text
