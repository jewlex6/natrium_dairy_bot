"""Bounded, metadata-free media for diary recognition."""

import asyncio
import base64
import hashlib
import io
import struct
from array import array
import wave

import imageio_ffmpeg
from PIL import Image, ImageOps

MAX_MEDIA_BYTES = 8 * 1024 * 1024
MAX_PHOTOS = 3
MAX_PHOTO_PIXELS = 25_000_000
MAX_VOICE_SECONDS = 120
VOICE_DECODE_TIMEOUT = 10
PHOTO_ERROR = "Пришлите до трёх фото JPEG, PNG или WebP, до 8 МиБ и 25 млн пикселей каждое."
VOICE_ERROR = "Не удалось прочитать голосовое. Запишите ещё раз или напишите текстом."
_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP")
_AUDIO_DEMUXERS = {"ogg": "ogg", "webm": "matroska", "m4a": "mov", "flac": "flac", "mp3": "mp3"}
_DECODE_SAMPLE_RATE = 16_000
_DECODE_FRAME_BYTES = 2


def _decode_photo(photo: bytes) -> tuple[bytes, str]:
    if not 0 < len(photo) <= MAX_MEDIA_BYTES:
        raise ValueError(PHOTO_ERROR)
    try:
        with Image.open(io.BytesIO(photo), formats=_IMAGE_FORMATS) as image:
            if image.width * image.height > MAX_PHOTO_PIXELS or getattr(image, "is_animated", False):
                raise ValueError(PHOTO_ERROR)
            image.verify()

        with Image.open(io.BytesIO(photo), formats=_IMAGE_FORMATS) as image:
            image.load()
            ImageOps.exif_transpose(image, in_place=True)
            clean = image if image.mode == "RGB" else image.convert("RGB")
            fingerprint = hashlib.sha256(f"{clean.width}x{clean.height}:".encode("ascii"))
            for top in range(0, clean.height, 64):
                rows = clean.crop((0, top, clean.width, min(top + 64, clean.height)))
                fingerprint.update(rows.tobytes())
            clean.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            clean.info.clear()
            encoded = io.BytesIO()
            clean.save(encoded, "JPEG", quality=90)
    except (OSError, ValueError, SyntaxError, OverflowError, struct.error, Image.DecompressionBombError):
        raise ValueError(PHOTO_ERROR) from None
    url = "data:image/jpeg;base64," + base64.b64encode(encoded.getvalue()).decode("ascii")
    return fingerprint.digest(), url


def image_urls(photos: tuple[bytes, ...]) -> tuple[str, ...]:
    unique = {}
    for photo in dict.fromkeys(photos):
        fingerprint, url = _decode_photo(photo)
        unique.setdefault(fingerprint, url)
    return tuple(unique.values())


def voice_format(voice: bytes) -> tuple[str, str]:
    result = _voice_signature(voice)
    if result[0] == "wav":
        _read_pcm(voice)
    return result


def _voice_signature(voice: bytes) -> tuple[str, str]:
    if not 0 < len(voice) <= MAX_MEDIA_BYTES:
        raise ValueError(VOICE_ERROR)
    if voice.startswith(b"OggS"):
        return "ogg", "audio/ogg"
    if voice.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm", "audio/webm"
    if voice.startswith(b"RIFF") and voice[8:12] == b"WAVE":
        return "wav", "audio/wav"
    if voice[4:8] == b"ftyp":
        return "m4a", "audio/mp4"
    if voice.startswith(b"fLaC"):
        return "flac", "audio/flac"
    if voice.startswith(b"ID3") or (len(voice) >= 2 and voice[0] == 255 and voice[1] & 224 == 224):
        return "mp3", "audio/mpeg"
    raise ValueError(VOICE_ERROR)


def _read_pcm(voice: bytes) -> tuple[bytes, int, int, int]:
    try:
        with wave.open(io.BytesIO(voice)) as audio:
            channels, width, rate, count, *_ = audio.getparams()
            if channels <= 0 or not 1 <= width <= 4 or rate <= 0 or count > rate * MAX_VOICE_SECONDS:
                raise ValueError(VOICE_ERROR)
            frames = audio.readframes(audio.getnframes())
            if len(frames) != count * channels * width:
                raise ValueError(VOICE_ERROR)
            _reject_silence(frames, width)
            return frames, channels, width, rate
    except (wave.Error, EOFError, struct.error):
        raise ValueError(VOICE_ERROR) from None


def _reject_silence(frames: bytes, width: int) -> None:
    # 8-bit PCM uses an unsigned midpoint. Wider PCM uses signed zero.
    silence = 128 if width == 1 else 0
    if frames.count(silence) == len(frames):
        raise ValueError(VOICE_ERROR)


def _write_pcm(frames: bytes, channels: int, width: int, rate: int) -> bytes:
    output = io.BytesIO()
    try:
        with wave.open(output, "wb") as audio:
            audio.setnchannels(channels)
            audio.setsampwidth(width)
            audio.setframerate(rate)
            audio.writeframes(frames)
    except (wave.Error, struct.error):
        raise ValueError(VOICE_ERROR) from None
    payload = output.getvalue()
    if len(payload) > MAX_MEDIA_BYTES:
        raise ValueError(VOICE_ERROR)
    return payload


async def clean_voice(voice: bytes) -> bytes:
    extension, _ = _voice_signature(voice)
    if extension == "wav":
        return _write_pcm(*_read_pcm(voice))
    frames = await _decode_compressed(voice, _AUDIO_DEMUXERS[extension])
    _reject_silence(frames, _DECODE_FRAME_BYTES)
    # Lossy decoders can introduce a few counts of noise into digital silence.
    samples = array("h", frames)
    if struct.pack("=H", 1) != b"\x01\x00":
        samples.byteswap()
    if all(-8 <= sample <= 8 for sample in samples):
        raise ValueError(VOICE_ERROR)
    return _write_pcm(frames, 1, _DECODE_FRAME_BYTES, _DECODE_SAMPLE_RATE)


async def _send_audio(process: asyncio.subprocess.Process, voice: bytes) -> None:
    try:
        process.stdin.write(voice)
        await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        process.stdin.close()


async def _decode_compressed(voice: bytes, demuxer: str) -> bytes:
    limit = MAX_VOICE_SECONDS * _DECODE_SAMPLE_RATE * _DECODE_FRAME_BYTES
    # Decode one sample beyond the accepted duration to detect overly long clips.
    # Round up in FFmpeg's microsecond time base.
    output_duration = f"{MAX_VOICE_SECONDS + 0.000063:.6f}"
    try:
        async with asyncio.timeout(VOICE_DECODE_TIMEOUT):
            process = await asyncio.create_subprocess_exec(
                imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "quiet", "-xerror",
                "-max_alloc", str(64 * 1024 * 1024), "-filter_threads", "1",
                "-protocol_whitelist", "pipe", "-threads", "1", "-f", demuxer, "-i", "pipe:0",
                "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
                "-t", output_duration, "-ac", "1", "-ar", str(_DECODE_SAMPLE_RATE),
                "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env={},
            )
            writer = asyncio.create_task(_send_audio(process, voice))
            try:
                try:
                    await process.stdout.readexactly(limit + 1)
                except asyncio.IncompleteReadError as end:
                    frames = end.partial
                else:
                    raise ValueError(VOICE_ERROR)
                if await process.wait() or len(frames) % _DECODE_FRAME_BYTES:
                    raise ValueError(VOICE_ERROR)
                await writer
                return frames
            finally:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                writer.cancel()
                # Drain the bounded pipe after kill so asyncio can reap the child.
                await process.stdout.read()
                await process.wait()
                await asyncio.gather(writer, return_exceptions=True)
    except (OSError, RuntimeError, TimeoutError):
        raise ValueError(VOICE_ERROR) from None
