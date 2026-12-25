"""Загрузка сида каталога и текстов с сохранением правок администратора.

Алгоритм для каждой записи (по стабильному ключу):
  * записи нет — создаём, seed_snapshot = значения сида;
  * запись есть — для каждого поля: если текущее значение совпадает с seed_snapshot
    (админ поле не трогал), берём новое значение сида; иначе оставляем правку.
    Поля без прежнего снимка считаем редакторскими.
    Затем seed_snapshot обновляется до нового сида.
Записи, которых нет в сиде, не удаляются. Материалы, удалённые в админке (deleted_content_items), не создаются заново. Повторная загрузка не меняет количество строк.

После загрузки показ у назначений всех активных уровней приводится к каталогу (`level_sync.sync_level`).
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import BotText, ContentItem, DeletedContentItem, Direction, Level, LevelChallenge, PraisePhrase
from natrium.seed.catalog_data import DIRECTIONS, LEVELS, LIBRARY, MAIN_LEVEL_COUNTS
from natrium.seed.praise_data import PRAISE
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services.challenges import DEFAULT_POINTS, WEEKS
from natrium.services.level_sync import sync_level

DIRECTION_FIELDS = ("title", "emoji", "position", "description")
LEVEL_FIELDS = (
    "direction_code", "position", "tier", "difficulty", "title", "task_text", "checklist_template", "cadence",
    "target_per_week", "target_choices", "min_start_per_week", "day_mode", "report_scope",
    "plan_b_text", "plan_b_target_per_week", "why_text", "materials_text", "prep_step_text",
    "required_params", "rules",
)
CONTENT_FIELDS = ("level_id", "topic", "role", "source_type", "title", "url", "status", "position")
TEXT_FIELDS = ("description", "body")
CHALLENGE_FIELDS = ("text", "points")
PRAISE_FIELDS = ("text", "is_active")

# Retired seed entries retain their IDs, snapshots and linked content.
RETIRED_LEVEL_KEYS = {
    "nutrition.shopping", "nutrition.snack_formula", "nutrition.mindful_eating",
    "sleep.caffeine_cutoff", "sleep.evening_ritual",
    "activity.sitting_breaks", "activity.walk_40", "activity.three_activities",
    "activity.walk_50", "activity.active_weekend",
}


@dataclass
class SeedReport:
    created: dict[str, int] = field(default_factory=dict)
    updated_fields: dict[str, int] = field(default_factory=dict)
    kept_admin_edits: dict[str, int] = field(default_factory=dict)
    assignments_updated: int = 0  # незакрытые задания учеников, у которых изменился показ

    def bump(self, bucket: dict[str, int], name: str, n: int = 1) -> None:
        bucket[name] = bucket.get(name, 0) + n

    def summary(self) -> str:
        names = sorted(set(self.created) | set(self.updated_fields) | set(self.kept_admin_edits))
        parts = [
            f"{n}: создано {self.created.get(n, 0)}, обновлено полей {self.updated_fields.get(n, 0)}, "
            f"сохранено правок {self.kept_admin_edits.get(n, 0)}"
            for n in names
        ]
        if self.assignments_updated:
            parts.append(f"обновлено заданий учеников: {self.assignments_updated}")
        return "; ".join(parts) or "изменений нет"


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
    rec = {k: v for k, v in raw.items() if k not in ("materials", "challenges")}
    rec.setdefault("report_scope", "day")
    rec.setdefault("required_params", [])
    rec.setdefault("rules", {})
    rec.setdefault("prep_step_text", None)
    rec.setdefault("tier", "main" if rec["position"] <= MAIN_LEVEL_COUNTS[rec["direction_code"]] else "advanced")
    return rec


async def _prepare_level_positions(session: AsyncSession, records: list[dict[str, Any]],
                                   report: SeedReport) -> list[dict[str, Any]]:
    """Reserve editor positions first, resolve seed collisions, and move retired rows out of the path."""
    existing = {obj.key: obj for obj in (await session.scalars(
        select(Level).order_by(Level.key).with_for_update()
    )).all()}
    groups = sorted({rec.get("direction_code") for rec in records}, key=str)
    result = [dict(rec) for rec in records]
    for group in groups:
        wanted = [rec for rec in result if rec.get("direction_code") == group]
        rows = [obj for obj in existing.values() if getattr(obj, "direction_code", None) == group]
        keys = {rec["key"] for rec in wanted}
        positions: dict[str, int] = {}
        tier_positions = {
            tier: {rec["position"] for rec in wanted if rec.get("tier") == tier}
            for tier in {rec.get("tier") for rec in wanted}
        }
        last_seed_position = max(rec["position"] for rec in wanted)
        occupied: set[int] = set()
        # Reserve editorial positions regardless of tier, and retain archived
        # slots already outside the seed path.
        for obj in rows:
            snapshot = obj.seed_snapshot or {}
            if (
                (obj.key in keys and obj.position != snapshot.get("position"))
                or ".custom_" in obj.key
                or (obj.key not in keys and obj.key in RETIRED_LEVEL_KEYS and not obj.is_active
                    and obj.position > last_seed_position)
            ):
                positions[obj.key] = obj.position
                occupied.add(obj.position)
        for rec in sorted(wanted, key=lambda item: item["position"]):
            if rec["key"] not in positions and rec["position"] not in occupied:
                positions[rec["key"]] = rec["position"]
                occupied.add(rec["position"])
        for rec in sorted(wanted, key=lambda item: item["position"]):
            if rec["key"] not in positions:
                available = tier_positions[rec.get("tier")] - occupied
                if available:
                    pos = min(available, key=lambda candidate: (abs(candidate - rec["position"]), candidate))
                else:
                    pos = last_seed_position + 1
                    while pos in occupied:
                        pos += 1
                positions[rec["key"]] = pos
                occupied.add(pos)
        for obj in rows:
            if obj.key in positions:
                continue
            if obj.key not in keys:
                if obj.key in RETIRED_LEVEL_KEYS and obj.is_active:
                    obj.is_active = False
                    report.bump(report.updated_fields, "levels")
                if obj.position > last_seed_position and obj.position not in occupied:
                    pos = obj.position
                else:
                    pos = last_seed_position + 1
                    while pos in occupied:
                        pos += 1
                positions[obj.key] = pos
                occupied.add(pos)

        for obj in [obj for obj in rows if obj.position != positions[obj.key]]:
            old_snapshot = obj.seed_snapshot
            obj.position = positions[obj.key]
            report.bump(report.updated_fields, "levels")
            if old_snapshot is not None:
                # _upsert must see the resolved position as the existing seed position.
                obj.seed_snapshot = {**old_snapshot, "position": obj.position}
        for rec in wanted:
            rec["position"] = positions[rec["key"]]
    await session.flush()
    return result


async def seed_catalog(session: AsyncSession) -> SeedReport:
    """Загружает направления, уровни, материалы и тексты. Коммит — на вызывающем."""
    report = SeedReport()
    await _upsert(session, Direction, "code", DIRECTIONS, DIRECTION_FIELDS, report, "directions")

    level_records = await _prepare_level_positions(session, [_level_record(raw) for raw in LEVELS], report)
    levels = await _upsert(session, Level, "key", level_records, LEVEL_FIELDS, report, "levels")

    for raw in LEVELS:
        obj = levels[raw["key"]]
        obj.seed_snapshot = {**obj.seed_snapshot, "position": raw["position"]}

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
    deleted = set((await session.scalars(select(DeletedContentItem.key))).all())
    content_records = [rec for rec in content_records if rec["key"] not in deleted]
    await _upsert(session, ContentItem, "key", content_records, CONTENT_FIELDS, report, "content_items")
    await _upsert_challenges(session, levels, report)
    await _upsert(session, BotText, "key", BOT_TEXTS, TEXT_FIELDS, report, "bot_texts")
    await _upsert_praise(session, report)
    active = select(Level).where(Level.is_active.is_(True)).order_by(Level.id).execution_options(populate_existing=True)
    for level in (await session.scalars(active)).all():
        report.assignments_updated += await sync_level(session, level)
    return report


async def _upsert_challenges(session: AsyncSession, levels: dict[str, Level], report: SeedReport) -> None:
    """Оба места каждого уровня каталога, включая пропуски; ключ — (уровень, неделя), правки админа сохраняются."""
    existing = {(c.level_id, c.week): c for c in (await session.scalars(
        select(LevelChallenge).order_by(LevelChallenge.id).with_for_update().execution_options(populate_existing=True)
    )).all()}
    for raw in LEVELS:
        level_id = levels[raw["key"]].id
        for week, text in zip(WEEKS, raw["challenges"]):
            record = {"text": text, "points": DEFAULT_POINTS}
            obj = existing.get((level_id, week))
            if obj is None:
                session.add(LevelChallenge(level_id=level_id, week=week, seed_snapshot=dict(record), **record))
                report.bump(report.created, "level_challenges")
            else:
                _apply(obj, record, CHALLENGE_FIELDS, report, "level_challenges")
    await session.flush()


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
        "level_challenges": await count(LevelChallenge),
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
