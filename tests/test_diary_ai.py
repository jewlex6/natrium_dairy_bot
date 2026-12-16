import asyncio
import base64
import json
import re
import struct
import subprocess
import wave
from io import BytesIO
from threading import BoundedSemaphore
from types import SimpleNamespace
from unittest.mock import AsyncMock

import imageio_ffmpeg
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pydantic import SecretStr

from natrium.services import diary_ai as ai
from natrium.services.nutrition import corrections
from natrium.services.nutrition import media
from natrium.services.nutrition.meals import Food


@pytest.fixture
def ai_settings():
    return SimpleNamespace(
        openai_api_key=SecretStr("test-value"), openai_model="gpt-6-luna", openai_transcribe_model="gpt-transcribe",
    )


def _response(*items):
    estimate = ai.Recognition(meal_name="Обед", items=list(items))
    return {"status": "completed", "output": [
        {"type": "reasoning"},
        {"type": "message", "content": [{"type": "output_text", "text": estimate.model_dump_json()}]},
    ]}


def _voice_wav(*, duration=1, silent=False):
    output = BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        tone = struct.pack("<16h", *([4000] * 8 + [-4000] * 8))
        audio.writeframes((bytes(len(tone)) if silent else tone) * int(500 * duration))
    return output.getvalue()


def _compressed_voice(container, codec, *, silent=False, duration=1, extra=()):
    return subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
            "-f", "wav", "-i", "pipe:0", "-c:a", codec, "-metadata", "title=private voice tag",
            *extra, "-f", container, "pipe:1",
        ],
        input=_voice_wav(duration=duration, silent=silent),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=True,
    ).stdout


async def test_recognition_uses_portion_weighted_macros(monkeypatch, ai_settings):
    post = AsyncMock(return_value=_response(
        ai.Portion(name="Курица", estimated=False, grams=100, kcal=165, protein=31, fat=3.6, carbs=0),
        ai.Portion(name="Рис", estimated=False, grams=200, kcal=260, protein=5, fat=0, carbs=58),
    ))
    monkeypatch.setattr(ai, "_post", post)
    result = await ai.analyze(ai_settings, text="Курица 100 г, рис 200 г")
    assert result["name"] == "Обед"
    assert result["grams"] == 300
    assert result["per100"] == pytest.approx({"kcal": 425 / 3, "protein": 12, "fat": 1.2, "carbs": 58 / 3})
    first, second = result["items"]
    assert first["per100"] == {"kcal": 165, "protein": 31, "fat": 3.6, "carbs": 0}
    assert second["per100"] == {"kcal": 130, "protein": 2.5, "fat": 0, "carbs": 29}
    assert [item["name"] for item in result["items"]] == ["Курица", "Рис"]
    assert first["id"] != second["id"]
    assert all(item["source"] == "ai" and item["estimated"] is False for item in result["items"])
    assert post.call_args.args[1] == "responses"
    body = post.call_args.kwargs["json"]
    assert body["model"] == "gpt-6-luna"
    assert body["store"] is False
    assert body["text"]["format"]["strict"] is True


async def test_voice_transcription_and_photo_are_one_input(monkeypatch, ai_settings):
    post = AsyncMock(side_effect=[
        {"text": "Творог 150 граммов"},
        _response(ai.Portion(name="Творог", estimated=False, grams=150, kcal=180, protein=27, fat=5, carbs=6)),
    ])
    monkeypatch.setattr(ai, "_post", post)
    photo = BytesIO()
    Image.new("RGB", (10, 10)).save(photo, "PNG")
    result = await ai.analyze(ai_settings, text="Обед", photo=photo.getvalue(), voice=_voice_wav())
    assert result["grams"] == 150
    voice_call, analysis_call = post.call_args_list
    assert voice_call.args[1] == "audio/transcriptions"
    assert voice_call.kwargs["data"]().content_type.startswith("multipart/form-data")
    content = analysis_call.kwargs["json"]["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": "Обед\nТворог 150 граммов"}
    assert content[1]["image_url"].startswith("data:image/jpeg;base64,")


@pytest.mark.parametrize("kwargs", [{}, {"photo": b"invalid"}, {"voice": b"invalid"}])
async def test_invalid_media_or_empty_input_never_reaches_provider(monkeypatch, ai_settings, kwargs):
    post = AsyncMock()
    monkeypatch.setattr(ai, "_post", post)
    with pytest.raises(ValueError):
        await ai.analyze(ai_settings, **kwargs)
    post.assert_not_called()


@pytest.mark.parametrize("items", [
    [],
    [ai.Portion(name="Булочка", estimated=False, grams=30, kcal=0, protein=0, fat=0, carbs=0)],
    [ai.Portion(name="Яблоко", estimated=False, grams=20, kcal=500, protein=10, fat=20, carbs=30)],
])
async def test_rejects_unrecognized_or_implausible_food(monkeypatch, ai_settings, items):
    monkeypatch.setattr(ai, "_post", AsyncMock(return_value=_response(*items)))
    with pytest.raises(ValueError, match=ai.UNCLEAR):
        await ai.analyze(ai_settings, text="Еда")


async def test_missing_key_returns_safe_unavailable(monkeypatch, ai_settings):
    post = AsyncMock()
    monkeypatch.setattr(ai, "_post", post)
    ai_settings.openai_api_key = None
    with pytest.raises(RuntimeError, match=ai.UNAVAILABLE):
        await ai.analyze(ai_settings, text="Еда")
    post.assert_not_called()


def _picture(color, *, metadata=None):
    stream = BytesIO()
    Image.new("RGB", (12, 10), color).save(stream, "PNG", pnginfo=metadata)
    return stream.getvalue()


def _chicken(**updates):
    return ai.Portion(**{
        "name": "Курица", "estimated": True, "grams": 50,
        "kcal": 80, "protein": 15, "fat": 2, "carbs": 0, **updates,
    })


async def test_album_passes_distinct_views_and_keeps_distinct_servings(monkeypatch, ai_settings):
    post = AsyncMock(return_value=_response(_chicken(), _chicken(), _chicken(name="Индейка")))
    monkeypatch.setattr(ai, "_post", post)
    metadata = PngInfo()
    metadata.add_text("Comment", "private metadata")
    result = await ai.analyze(ai_settings, text="Две порции курицы и индейка", photos=(
        _picture("red", metadata=metadata), _picture("red"), _picture("blue"),
    ))

    post.assert_awaited_once()
    request = post.call_args.kwargs["json"]
    assert "count it only once" in request["instructions"]
    assert "Preserve\ndistinct dishes and distinct servings" in request["instructions"]
    description, *images = request["input"][0]["content"]
    assert description["text"] == "Две порции курицы и индейка"
    assert len(images) == 2
    for attachment in images:
        encoded = attachment["image_url"].split(",", 1)[1]
        with Image.open(BytesIO(base64.b64decode(encoded))) as image:
            assert image.format == "JPEG"
            assert "Comment" not in image.info
            assert not image.getexif()
    assert [item["name"] for item in result["items"]] == ["Курица", "Курица", "Индейка"]


@pytest.mark.parametrize("exact_duplicate", [True, False])
async def test_three_photo_album_or_exact_duplicate(monkeypatch, ai_settings, exact_duplicate):
    post = AsyncMock(return_value=_response(_chicken()))
    monkeypatch.setattr(ai, "_post", post)
    red = _picture("red")
    photos = (red, red if exact_duplicate else _picture("blue"), _picture("green"))
    await ai.analyze(ai_settings, photos=photos)
    assert len(post.call_args.kwargs["json"]["input"][0]["content"]) == (2 if exact_duplicate else 3)


@pytest.mark.parametrize("kind", ["too-many", "both-arguments", "too-large", "damaged", "animated", "too-many-pixels"])
async def test_rejects_invalid_images_in_album(monkeypatch, ai_settings, kind):
    post = AsyncMock()
    monkeypatch.setattr(ai, "_post", post)
    photo = _picture("red")
    kwargs = {"photos": (photo,)}
    if kind == "too-many":
        kwargs["photos"] = (photo,) * 4
    elif kind == "both-arguments":
        kwargs["photo"] = photo
    elif kind == "too-large":
        kwargs["photos"] = (photo, b"x" * (ai.MAX_MEDIA_BYTES + 1))
    elif kind == "damaged":
        kwargs["photos"] = (photo, photo[:len(photo) // 2])
    elif kind == "too-many-pixels":
        monkeypatch.setattr("natrium.services.nutrition.media.MAX_PHOTO_PIXELS", 119)
    else:
        stream = BytesIO()
        first, second = (Image.new("RGB", (12, 10), color) for color in ("red", "blue"))
        first.save(stream, "PNG", save_all=True, append_images=[second])
        kwargs["photos"] = (photo, stream.getvalue())
    with pytest.raises(ValueError, match=re.escape(ai.PHOTO_ERROR)):
        await ai.analyze(ai_settings, **kwargs)
    post.assert_not_called()


def _label(**updates):
    amount = ai.LabelAmount
    return ai.LabelReading(**{
        "basis": "serving", "mass": amount(value=50, unit="г"),
        "energy": amount(value=418.4, unit="kJ"),
        "protein": amount(value=10000, unit="mg"),
        "fat": amount(value=4, unit="г"), "carbs": amount(value=6, unit="g"),
        **updates,
    })


async def test_label_normalizes_mixed_units_and_keeps_source_on_add(monkeypatch, ai_settings):
    post = AsyncMock(return_value=_response(_chicken(label=_label())))
    monkeypatch.setattr(ai, "_post", post)
    result = await ai.analyze(ai_settings, photo=_picture("red"))
    item, = result["items"]
    assert item["source"] == "label"
    assert item["estimated"] is True
    assert item["per100"] == {"kcal": 200, "protein": 20, "fat": 8, "carbs": 12}
    added, = corrections.add([], Food.model_validate(result))
    assert added.source == "label"
    assert added.id != item["id"]


@pytest.mark.parametrize("label", [
    _label(basis="per_100g"),
    _label(basis="per_100ml"),
    _label(mass=ai.LabelAmount(value=50, unit="ml")),
    _label(energy=ai.LabelAmount(value=100, unit="g")),
    _label(protein=ai.LabelAmount(value=10, unit="")),
    _label(fat=ai.LabelAmount(value=80, unit="g")),
])
async def test_invalid_label_falls_back_to_ai(monkeypatch, ai_settings, label):
    post = AsyncMock(return_value=_response(_chicken(label=label)))
    monkeypatch.setattr(ai, "_post", post)
    result = await ai.analyze(ai_settings, photo=_picture("red"))
    assert result["items"][0]["source"] == "ai"
    assert result["per100"]["kcal"] == 160


async def test_text_only_label_claim_is_ignored_and_reference_is_exact(monkeypatch, ai_settings):
    post = AsyncMock(return_value=_response(
        _chicken(label=_label()),
        _chicken(name="Сахар-песок"),
        _chicken(name="Вода с сиропом"),
    ))
    monkeypatch.setattr(ai, "_post", post)
    result = await ai.analyze(ai_settings, text="Курица, сахар-песок и вода с сиропом")
    assert [item["source"] for item in result["items"]] == ["ai", "reference", "ai"]
    assert result["items"][1]["per100"] == {"kcal": 400, "protein": 0, "fat": 0, "carbs": 100}


@pytest.mark.parametrize("include_source_claim", [False, True])
async def test_provider_payload_legacy_shape_or_untrusted_source(monkeypatch, ai_settings, include_source_claim):
    item = _chicken().model_dump(exclude={"label"})
    if include_source_claim:
        item["source"] = "label"
    payload = _response(_chicken())
    payload["output"][1]["content"][0]["text"] = json.dumps({"meal_name": "Обед", "items": [item]})
    monkeypatch.setattr(ai, "_post", AsyncMock(return_value=payload))
    if include_source_claim:
        with pytest.raises(RuntimeError, match=ai.UNAVAILABLE):
            await ai.analyze(ai_settings, photo=_picture("red"))
    else:
        result = await ai.analyze(ai_settings, photo=_picture("red"))
        assert result["items"][0]["source"] == "ai"


@pytest.mark.parametrize("transcript", ["", "   ", " … "])
async def test_empty_transcript_stops_before_recognition(monkeypatch, ai_settings, transcript):
    post = AsyncMock(return_value={"text": transcript})
    monkeypatch.setattr(ai, "_post", post)
    with pytest.raises(ValueError):
        await ai.analyze(ai_settings, photo=_picture("red"), voice=_voice_wav())
    post.assert_awaited_once()
    assert post.call_args.args[1] == "audio/transcriptions"


async def test_pcm_silence_is_rejected_before_provider(monkeypatch, ai_settings):
    stream = BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes([128]) * 8000)
    post = AsyncMock()
    monkeypatch.setattr(ai, "_post", post)
    with pytest.raises(ValueError):
        await ai.transcribe(ai_settings, stream.getvalue())
    post.assert_not_called()


async def test_tagged_wav_upload_is_rebuilt_and_canonical_wav_is_unchanged(monkeypatch, ai_settings):
    original = _voice_wav()
    assert await media.clean_voice(original) == original
    tag = b"INFOINAM" + struct.pack("<I", 20) + b"private voice tag\x00\x00\x00"
    chunks = original[8:36] + b"LIST" + struct.pack("<I", len(tag)) + tag + original[36:]
    tagged = b"RIFF" + struct.pack("<I", len(chunks)) + chunks
    upload = BytesIO()

    async def provider(client, path, **kwargs):
        assert path == "audio/transcriptions"
        payload = kwargs["data"]()

        class Writer:
            async def write(self, data):
                upload.write(data)

        await payload.write(Writer())
        return {"text": "Курица"}

    monkeypatch.setattr(ai, "_post", provider)
    assert await ai.transcribe(ai_settings, tagged) == "Курица"
    body = upload.getvalue()
    assert b"private voice tag" not in body
    assert b'filename="voice.wav"' in body
    assert b"audio/wav" in body
    assert original in body


@pytest.mark.parametrize(("container", "codec", "extra", "extension"), [
    ("ogg", "libopus", (), "ogg"),
    ("webm", "libopus", (), "webm"),
    ("mp4", "aac", ("-movflags", "+empty_moov+frag_keyframe"), "m4a"),
    ("flac", "flac", (), "flac"),
    ("mp3", "libmp3lame", (), "mp3"),
])
async def test_compressed_voice_is_decoded_without_tags(container, codec, extra, extension):
    voice = _compressed_voice(container, codec, extra=extra)
    assert media.voice_format(voice)[0] == extension
    assert b"private voice tag" in voice
    cleaned = await media.clean_voice(voice)
    assert b"private voice tag" not in cleaned
    with wave.open(BytesIO(cleaned)) as audio:
        assert audio.getframerate() == 16_000
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert any(audio.readframes(audio.getnframes()))


@pytest.mark.parametrize("kind", ["silent", "too-long", "damaged", "timeout"])
async def test_invalid_compressed_voice_never_reaches_provider(monkeypatch, ai_settings, kind):
    post = AsyncMock()
    monkeypatch.setattr(ai, "_post", post)
    if kind == "damaged":
        voice = b"OggSbroken"
    elif kind == "silent":
        voice = _compressed_voice("flac", "flac", silent=True)
    else:
        voice = _compressed_voice("flac", "flac", duration=1.5)
        if kind == "too-long":
            monkeypatch.setattr(media, "MAX_VOICE_SECONDS", 1)
        else:
            monkeypatch.setattr(media, "VOICE_DECODE_TIMEOUT", 0)
    with pytest.raises(ValueError) as error:
        await ai.transcribe(ai_settings, voice)
    assert str(error.value) == ai.VOICE_ERROR
    post.assert_not_called()


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("with_voice", [False, True])
async def test_provider_failures_safe_and_never_retried(monkeypatch, ai_settings, status, with_voice):
    response = SimpleNamespace(status=status, json=AsyncMock(return_value={"error": "private"}))
    connection = AsyncMock()
    connection.__aenter__.return_value = response
    client = SimpleNamespace(post=lambda *args, **kwargs: connection)
    client_context = AsyncMock()
    client_context.__aenter__.return_value = client
    monkeypatch.setattr(ai, "_client", lambda settings: client_context)
    arguments = {"voice": _voice_wav()} if with_voice else {"text": "Курица"}
    with pytest.raises(RuntimeError) as error:
        await ai.analyze(ai_settings, **arguments)
    assert str(error.value) == ai.UNAVAILABLE
    connection.__aenter__.assert_awaited_once()
    response.json.assert_not_called()


async def test_combined_timeout_includes_transcription_and_releases_slot(monkeypatch, ai_settings):
    paths = []

    async def provider(client, path, **kwargs):
        paths.append(path)
        if path == "audio/transcriptions":
            return {"text": "Курица"}
        await asyncio.Future()

    monkeypatch.setattr(ai, "_post", provider)
    monkeypatch.setattr(ai, "OPERATION_TIMEOUT", 0.1)
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(ai, "_operation_slots", slots)
    with pytest.raises(RuntimeError, match=ai.UNAVAILABLE):
        await ai.analyze(ai_settings, voice=_voice_wav())
    assert paths == ["audio/transcriptions", "responses"]
    assert slots.acquire(blocking=False)
    slots.release()


async def test_process_slot_is_shared_by_transcription_and_analysis(monkeypatch, ai_settings):
    monkeypatch.setattr(ai, "_operation_slots", BoundedSemaphore(1))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def provider(client, path, **kwargs):
        assert path == "audio/transcriptions"
        entered.set()
        await release.wait()
        return {"text": "Курица"}

    monkeypatch.setattr(ai, "_post", provider)
    task = asyncio.create_task(ai.transcribe(ai_settings, _voice_wav()))
    try:
        await entered.wait()
        with pytest.raises(RuntimeError, match=ai.UNAVAILABLE):
            await ai.analyze(ai_settings, text="Рис")
    finally:
        release.set()
        assert await task == "Курица"
