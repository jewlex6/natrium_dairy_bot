"""Картинка итогов этапа (1080×1080 PNG, Pillow, шрифты DejaVu с кириллицей) и сбор её данных.

`build_stage_payload` собирает из БД готовые строки (тексты — bot_texts `stage.*`), `render_stage_image(payload)`
рисует картинку только по payload (без БД): payload хранится в bot_outbox.payload и рендерится при отправке.
"""

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.services.progression_rules import counted_days, stage_title
from natrium.services.rewards import get_rewards
from natrium.services.rewards_rules import days_word
from natrium.services.texts import load_texts, render

FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
SIZE = 1080
# Палитра Mini App (docs/design/README.md): ровный графит и малиново-красный акцент.
BG = (43, 37, 39)
CARD = (255, 255, 255, 22)
ACCENT = (227, 25, 75)
WHITE = (255, 255, 255)
SOFT = (226, 210, 214)

STAGE_TEXT_KEYS = [
    "stage.image.title", "stage.image.weeks", "stage.image.days", "stage.image.done_times", "stage.image.level",
    "stage.image.checkpoints", "stage.image.no_checkpoints", "stage.image.points", "stage.image.status",
    "stage.image.best_streak", "stage.image.freezes", "stage.image.brand",
]


def _font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), size)


async def build_stage_payload(session: AsyncSession, user_id: int, stage: dict[str, Any]) -> dict[str, Any]:
    """Данные картинки: итог этапа (`week_summary.build_stage_summary_data`) + очки, статус, серия, заморозки."""
    t = await load_texts(session, STAGE_TEXT_KEYS)
    r = await get_rewards(session, user_id, lock=False)
    status = (await load_texts(session, [f"status.{r.status_key}"]))[f"status.{r.status_key}"]
    first, last = stage["first_week"], stage["last_week"]
    directions = []
    for d in stage["directions"]:
        directions.append({
            "title": d["title"], "value": render(t["stage.image.done_times"], n=d["done"]),
            "level": render(t["stage.image.level"], n=d["level_position"]) if d.get("level_position") else "",
        })
    return {
        "title": render(t["stage.image.title"], stage=stage["stage"], name=stage_title(stage["stage"])),
        "subtitle": render(t["stage.image.weeks"], first=first, last=last),
        "days_done": stage["completed_days"], "days_total": counted_days(stage),
        "days_label": render(t["stage.image.days"], done=stage["completed_days"], total=counted_days(stage)),
        "directions": directions,
        "checkpoints_head": t["stage.image.checkpoints"],
        "checkpoints": [c["title"] for c in stage["checkpoints"]] or [t["stage.image.no_checkpoints"]],
        "stats": [
            {"label": t["stage.image.points"], "value": str(r.earned_points)},
            {"label": t["stage.image.status"], "value": status},
            {"label": t["stage.image.best_streak"], "value": f"{r.best_streak} {days_word(r.best_streak)}"},
            {"label": t["stage.image.freezes"], "value": str(r.freezes)},
        ],
        "brand": t["stage.image.brand"],
    }


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def _fit(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> str:
    """Обрезает строку многоточием, если она не помещается."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _title_lines(
    draw: ImageDraw.ImageDraw, title: str, width: int,
) -> tuple[list[str], ImageFont.FreeTypeFont]:
    """Заголовок не выше одной крупной строки: мельче, затем две мелкие строки, затем многоточие."""
    title = " ".join(title.split())
    for size in (64, 52, 42):
        font = _font(True, size)
        if draw.textlength(title, font=font) <= width:
            return [title], font
    font = _font(True, 30)
    lines = _wrap(draw, title, font, width)
    if len(lines) > 2:
        lines = [lines[0], " ".join(lines[1:])]
    return [_fit(draw, line, font, width) for line in lines], font


def _plate(img: Image.Image, box: tuple[int, int, int, int], radius: int, fill: tuple[int, ...]) -> None:
    """Полупрозрачная скруглённая плашка (композитом: текст рисуется поверх уже после неё)."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill)
    img.alpha_composite(layer)


def _rings(img: Image.Image) -> None:
    """Тонкие окружности из правого верхнего угла и красная точка, как в шапке Mini App."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx, cy = SIZE, 0
    for r in (100, 170):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 255, 255, 30), width=3)
    x, y = cx - 100 * 0.82, cy + 100 * 0.57
    draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=ACCENT + (255,))
    img.alpha_composite(layer)


def render_stage_image(payload: dict[str, Any]) -> bytes:
    """PNG 1080×1080 по payload `build_stage_payload`."""
    img = Image.new("RGBA", (SIZE, SIZE), BG + (255,))
    _rings(img)
    draw = ImageDraw.Draw(img)
    pad = 72
    inner = SIZE - 2 * pad

    # заголовок
    sub_font = _font(False, 32)
    y = 56
    lines, title_font = _title_lines(draw, payload["title"], inner)
    for i, line in enumerate(lines):
        draw.text((pad, y + i * 36), line, font=title_font, fill=WHITE)
    y += 74
    draw.text((pad, y), payload["subtitle"], font=sub_font, fill=SOFT)
    y += 62

    # дни: подпись и полоса прогресса
    _plate(img, (pad, y, SIZE - pad, y + 124), 28, CARD)
    draw.text((pad + 32, y + 16), _fit(draw, payload["days_label"], _font(True, 40), inner - 64),
              font=_font(True, 40), fill=WHITE)
    bar_y, bar_w = y + 80, inner - 64
    _plate(img, (pad + 32, bar_y, pad + 32 + bar_w, bar_y + 24), 12, (255, 255, 255, 60))
    total = max(int(payload["days_total"]), 1)
    ratio = min(int(payload["days_done"]) / total, 1)
    if ratio > 0:
        _plate(img, (pad + 32, bar_y, pad + 32 + max(int(bar_w * ratio), 24), bar_y + 24), 12, ACCENT + (255,))
    y += 144

    # направления
    name_font, value_font, level_font = _font(True, 38), _font(True, 38), _font(False, 28)
    for d in payload["directions"][:3]:
        _plate(img, (pad, y, SIZE - pad, y + 80), 24, CARD)
        draw.text((pad + 32, y + 8), _fit(draw, d["title"], name_font, 360), font=name_font, fill=WHITE)
        if d.get("level"):
            draw.text((pad + 32, y + 48), d["level"], font=level_font, fill=SOFT)
        value = _fit(draw, d["value"], value_font, 520)
        draw.text((SIZE - pad - 32 - draw.textlength(value, font=value_font), y + 20), value, font=value_font,
                  fill=ACCENT)
        y += 90
    y += 6

    # чек-поинты
    draw.text((pad, y), payload["checkpoints_head"], font=_font(True, 34), fill=SOFT)
    y += 44
    item_font = _font(False, 30)
    for item in payload["checkpoints"][:3]:
        draw.text((pad + 8, y), _fit(draw, f"•  {item}", item_font, inner - 16), font=item_font, fill=WHITE)
        y += 38

    # итоговые показатели: 2×2 в нижней части
    tile_w, tile_h, gap = (inner - 24) // 2, 96, 16
    top = SIZE - 56 - 2 * tile_h - gap - 44
    label_font, stat_font = _font(False, 26), _font(True, 44)
    for i, stat in enumerate(payload["stats"][:4]):
        x = pad + (i % 2) * (tile_w + 24)
        ty = top + (i // 2) * (tile_h + gap)
        _plate(img, (x, ty, x + tile_w, ty + tile_h), 24, CARD)
        draw.text((x + 24, ty + 10), _fit(draw, stat["label"], label_font, tile_w - 48), font=label_font, fill=SOFT)
        draw.text((x + 24, ty + 40), _fit(draw, stat["value"], stat_font, tile_w - 48), font=stat_font, fill=WHITE)
    draw.ellipse((pad, SIZE - 53, pad + 18, SIZE - 35), fill=ACCENT)
    draw.text((pad + 30, SIZE - 60), payload["brand"], font=_font(True, 28), fill=SOFT)

    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()
