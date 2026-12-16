"""Synthetic media and expected portions for the stage 10 comparison."""

import io
import math
import struct
import wave
from dataclasses import dataclass

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class Portion:
    name: str
    grams: float
    kcal: float
    protein: float
    fat: float
    carbs: float
    estimated: bool = False


RICE = Portion("Рис", 120, 156, 3, 0, 36, True)
EGG = Portion("Яйцо", 50, 72, 6, 5, 0.5, True)
YOGURT = Portion("Йогурт", 150, 114, 6, 3, 15)
APPLE = Portion("Яблоко", 100, 52, 0, 0, 13)
OATS = Portion("Овсянка", 60, 216, 6, 4, 39)


@dataclass(frozen=True)
class View:
    marker: tuple[int, int, int]
    portion: Portion
    angle: int = 0

    def png(self) -> bytes:
        image = Image.new("RGB", (320, 240), "#b3a392")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 63, 47), fill=self.marker)
        if self.portion == YOGURT:
            draw.rounded_rectangle((70, 32, 250, 228), radius=16, fill="white", outline="black")
            draw.multiline_text(
                (90, 56), "YOGURT | 150 g\n\nper 100 g\n76 kcal\nP 4 g  F 2 g  C 10 g",
                fill="black",
            )
        else:
            half_height = 76 - self.angle
            draw.ellipse((55, 128 - half_height, 265, 128 + half_height), fill="white")
            if self.portion == RICE:
                for grain in range(48):
                    x = 113 + (grain * 19 + self.angle) % 94
                    y = 128 - half_height // 2 + grain * 17 % half_height
                    draw.ellipse((x, y, x + 8, y + 3), fill="#cabb83")
            else:
                draw.ellipse((111, 94, 209, 162), fill="#fff1cb")
                draw.ellipse((137, 107, 183, 149), fill="#f2ae14")
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()


RICE_VIEWS = (
    View((220, 35, 35), RICE),
    View((30, 170, 60), RICE, angle=20),
    View((40, 75, 220), RICE, angle=42),
)
EGG_VIEW = View((215, 45, 190), EGG)
LABEL_VIEW = View((225, 195, 25), YOGURT)
VIEWS = (*RICE_VIEWS, EGG_VIEW, LABEL_VIEW)

APPLE_TEXT = "Яблоко 100 г"
OATS_TRANSCRIPT = "Овсянка 60 г"


def voice_sample() -> bytes:
    """A valid PCM WAV identified by the fake transcriber as a fixed utterance."""
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        frames = [
            round(2000 * math.sin(math.tau * frequency * i / 8000))
            for frequency in (440, 550)
            for i in range(1600)
        ]
        audio.writeframes(struct.pack(f"<{len(frames)}h", *frames))
    return output.getvalue()


@dataclass(frozen=True)
class Case:
    name: str
    expected: tuple[Portion, ...]
    photos: tuple[bytes, ...] = ()
    text: str = ""
    voice: bytes | None = None


def make_cases() -> tuple[Case, ...]:
    rice = tuple(view.png() for view in RICE_VIEWS)
    egg = EGG_VIEW.png()
    voice = voice_sample()
    return (
        Case("label", (YOGURT,), (LABEL_VIEW.png(),)),
        Case("one_plate_three_views", (RICE,), rice),
        Case("different_dishes", (RICE, EGG), (rice[0], egg)),
        Case("text", (APPLE,), text=APPLE_TEXT),
        Case("voice", (OATS,), voice=voice),
        Case("text_and_voice", (APPLE, OATS), text=APPLE_TEXT, voice=voice),
        Case("album_text_voice", (RICE, EGG, APPLE, OATS), (rice[0], egg), APPLE_TEXT, voice),
    )
