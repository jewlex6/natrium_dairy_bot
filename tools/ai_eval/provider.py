"""In-process stand-in for the two HTTP endpoints used by diary_ai."""

import base64
import io
import json
from dataclasses import asdict
from email import policy
from email.parser import BytesParser

from PIL import Image

from .fixtures import APPLE, APPLE_TEXT, OATS, OATS_TRANSCRIPT, VIEWS, Portion, voice_sample


class BodyBuffer(io.BytesIO):
    async def write(self, chunk: bytes) -> None:
        super().write(chunk)


class Response:
    status = 200

    def __init__(self, payload: dict):
        self.payload = payload

    async def json(self) -> dict:
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    def release(self) -> None:
        pass

    async def wait_for_close(self) -> None:
        pass


def read_image(image_url: str) -> tuple[Portion, int]:
    header, encoded = image_url.split(",", 1)
    if header not in {"data:image/jpeg;base64", "data:image/png;base64", "data:image/webp;base64"}:
        raise AssertionError("Expected an inline image")
    raw = base64.b64decode(encoded, validate=True)
    with Image.open(io.BytesIO(raw)) as image:
        pixel = image.convert("RGB").getpixel((image.width // 10, image.height // 10))
    for view in VIEWS:
        if max(abs(actual - expected) for actual, expected in zip(pixel, view.marker)) <= 24:
            return view.portion, len(raw)
    raise AssertionError("Unknown image marker")


class Provider:
    def __init__(self):
        self.calls = {"responses": 0, "audio/transcriptions": 0}
        self.request_body_bytes = 0
        self.photo_count = 0
        self.photo_bytes = 0
        self.voice_bytes = 0

    async def request(self, method, url, *, json=None, data=None, **kwargs):
        prefix = "https://api.openai.com/v1/"
        url = str(url)
        endpoint = url.removeprefix(prefix)
        if method != "POST" or url != prefix + endpoint or endpoint not in self.calls:
            raise AssertionError(f"Unexpected HTTP request in offline evaluator: {method} {url}")
        self.calls[endpoint] += 1
        if endpoint == "responses" and json is not None and data is None:
            body = encode_json(json)
            self.request_body_bytes += len(body)
            return Response(self.recognize(body))
        if endpoint == "audio/transcriptions" and data is not None and json is None:
            writer = data()
            buffer = BodyBuffer()
            await writer.write(buffer)
            body = buffer.getvalue()
            self.request_body_bytes += len(body)
            content_type = writer.headers["Content-Type"].encode("ascii")
            return Response(self.transcribe(content_type, body))
        raise AssertionError(f"Unexpected request body for {endpoint}")

    def recognize(self, body: bytes) -> dict:
        portions = {}
        for message in json.loads(body)["input"]:
            if message["role"] != "user":
                continue
            for part in message["content"]:
                if part["type"] == "input_image":
                    portion, size = read_image(part["image_url"])
                    self.photo_count += 1
                    self.photo_bytes += size
                    portions[portion.name] = portion
                elif part["type"] == "input_text":
                    if APPLE_TEXT in part["text"]:
                        portions[APPLE.name] = APPLE
                    if OATS_TRANSCRIPT in part["text"]:
                        portions[OATS.name] = OATS
                else:
                    raise AssertionError(f"Unknown input part: {part['type']}")
        recognition = {
            "meal_name": "Приём пищи" if portions else "",
            "items": [asdict(portion) for portion in portions.values()],
        }
        return {
            "status": "completed",
            "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": json.dumps(recognition)}],
            }],
        }

    def transcribe(self, content_type: bytes, body: bytes) -> dict:
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
        )
        files = [
            part.get_payload(decode=True)
            for part in message.iter_parts()
            if part.get_param("name", header="content-disposition") == "file"
        ]
        if len(files) != 1:
            raise AssertionError("Expected one audio file in multipart request")
        self.voice_bytes += len(files[0])
        return {"text": OATS_TRANSCRIPT if files[0] == voice_sample() else ""}


def encode_json(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")
