"""Загрузка сида каталога и текстов с сохранением правок администратора.

Алгоритм для каждой записи (по стабильному ключу):
  * записи нет — создаём, seed_snapshot = значения сида;
  * запись есть — для каждого поля: если текущее значение совпадает с seed_snapshot
    (админ поле не трогал), берём новое значение сида; иначе оставляем правку.
    Поля без прежнего снимка считаем редакторскими.
    Затем seed_snapshot обновляется до нового сида.
Записи, которых нет в сиде, не удаляются. Повторная загрузка не меняет количество строк.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import BotText, ContentItem, Direction, Level, MiniChallenge, PraisePhrase
from natrium.seed.catalog_data import DIRECTIONS, LEVELS, LIBRARY, MINI_CHALLENGES
from natrium.seed.praise_data import PRAISE
from natrium.seed.texts_data import BOT_TEXTS

DIRECTION_FIELDS = ("title", "emoji", "position", "description")
LEVEL_FIELDS = (
    "direction_code", "position", "tier", "difficulty", "title", "task_text", "checklist_template", "cadence",
    "target_per_week", "target_choices", "min_start_per_week", "day_mode", "report_scope",
    "plan_b_text", "plan_b_target_per_week", "why_text", "materials_text", "prep_step_text",
    "required_params", "rules",
)
CONTENT_FIELDS = ("level_id", "topic", "role", "source_type", "title", "url", "status", "position")
TEXT_FIELDS = ("description", "body")
CHALLENGE_FIELDS = ("position", "text")
PRAISE_FIELDS = ("text", "is_active")

MAIN_LEVELS_PER_DIRECTION = 6


@dataclass
class SeedReport:
    created: dict[str, int] = field(default_factory=dict)
    updated_fields: dict[str, int] = field(default_factory=dict)
    kept_admin_edits: dict[str, int] = field(default_factory=dict)

    def bump(self, bucket: dict[str, int], name: str, n: int = 1) -> None:
        bucket[name] = bucket.get(name, 0) + n

    def summary(self) -> str:
        names = sorted(set(self.created) | set(self.updated_fields) | set(self.kept_admin_edits))
        if not names:
            return "изменений нет"
        return "; ".join(
            f"{n}: создано {self.created.get(n, 0)}, обновлено полей {self.updated_fields.get(n, 0)}, "
            f"сохранено правок {self.kept_admin_edits.get(n, 0)}"
            for n in names
        )


def _apply(obj: Any, record: dict[str, Any], fields: tuple[str, ...], report: SeedReport, name: str) -> None:
    snapshot = obj.seed_snapshot or {}
    for f in fields:
        new = record.get(f)
        current = getattr(obj, f)
        if f in snapshot and current == snapshot[f]:
            if current != new:
                setattr(obj, f, new)
                report.bump(report.updated_fields, name)
        elif current != new:
            report.bump(report.kept_admin_edits, name)
    obj.seed_snapshot = {f: record.get(f) for f in fields}


async def _upsert(session: AsyncSession, model: type, key_attr: str, records: list[dict[str, Any]],
                  fields: tuple[str, ...], report: SeedReport, name: str) -> dict[str, Any]:
    stmt = select(model).order_by(getattr(model, key_attr)).with_for_update().execution_options(populate_existing=True)
    existing = {getattr(o, key_attr): o for o in (await session.scalars(stmt)).all()}
    result: dict[str, Any] = {}
    for rec in records:
        key = rec[key_attr]
        obj = existing.get(key)
        if obj is None:
            obj = model(**{key_attr: key}, **{f: rec.get(f) for f in fields})
            obj.seed_snapshot = {f: rec.get(f) for f in fields}
            session.add(obj)
            report.bump(report.created, name)
        else:
            _apply(obj, rec, fields, report, name)
        result[key] = obj
    await session.flush()
    return result


def _level_record(raw: dict[str, Any]) -> dict[str, Any]:
    rec = {k: v for k, v in raw.items() if k != "materials"}
    rec.setdefault("report_scope", "day")
    rec.setdefault("required_params", [])
    rec.setdefault("rules", {})
    rec.setdefault("prep_step_text", None)
    rec["tier"] = "main" if rec["position"] <= MAIN_LEVELS_PER_DIRECTION else "advanced"
    return rec


async def seed_catalog(session: AsyncSession) -> SeedReport:
    """Загружает направления, уровни, материалы и тексты. Коммит — на вызывающем."""
    report = SeedReport()
    await _upsert(session, Direction, "code", DIRECTIONS, DIRECTION_FIELDS, report, "directions")

    level_records = [_level_record(raw) for raw in LEVELS]
    levels = await _upsert(session, Level, "key", level_records, LEVEL_FIELDS, report, "levels")

    content_records: list[dict[str, Any]] = []
    for raw in LEVELS:
        level = levels[raw["key"]]
        for pos, m in enumerate(raw.get("materials", []), start=1):
            content_records.append({
                "key": f"{raw['key']}:{m['slug']}",
                "level_id": level.id, "topic": raw["direction_code"], "role": m["role"],
                "source_type": m["source_type"], "title": m["title"], "url": m["url"],
                "status": m["status"], "position": pos,
            })
    for pos, m in enumerate(LIBRARY, start=1):
        content_records.append({
            "key": f"library:{m['slug']}", "level_id": None, "topic": m["topic"], "role": m["role"],
            "source_type": m["source_type"], "title": m["title"], "url": m["url"],
            "status": m["status"], "position": pos,
        })
    await _upsert(session, ContentItem, "key", content_records, CONTENT_FIELDS, report, "content_items")
    await _upsert(session, MiniChallenge, "key", MINI_CHALLENGES, CHALLENGE_FIELDS, report, "mini_challenges")
    await _upsert(session, BotText, "key", BOT_TEXTS, TEXT_FIELDS, report, "bot_texts")
    await _upsert_praise(session, report)
    return report


async def _upsert_praise(session: AsyncSession, report: SeedReport) -> None:
    """Фразы похвалы: ключ — (набор, позиция), правки администратора (текст, выключение) сохраняются."""
    existing = {(p.set_key, p.position): p for p in (await session.scalars(select(PraisePhrase))).all()}
    for set_key, phrases in PRAISE.items():
        for position, phrase in enumerate(phrases, start=1):
            record = {"text": phrase, "is_active": True}
            obj = existing.get((set_key, position))
            if obj is None:
                obj = PraisePhrase(set_key=set_key, position=position, **record)
                obj.seed_snapshot = dict(record)
                session.add(obj)
                report.bump(report.created, "praise_phrases")
            else:
                _apply(obj, record, PRAISE_FIELDS, report, "praise_phrases")
    await session.flush()


async def catalog_counts(session: AsyncSession) -> dict[str, int]:
    async def count(model: type) -> int:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)

    return {
        "directions": await count(Direction),
        "levels": await count(Level),
        "content_items": await count(ContentItem),
        "mini_challenges": await count(MiniChallenge),
        "bot_texts": await count(BotText),
        "praise_phrases": await count(PraisePhrase),
    }


async def ordered_levels(session: AsyncSession) -> list[Level]:
    stmt = (
        select(Level)
        .join(Direction, Direction.code == Level.direction_code)
        .order_by(Direction.position, Level.position)
    )
    return list((await session.scalars(stmt)).all())
