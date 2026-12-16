"""Общие черновики дневника. Вызывающий код блокирует пользователя до вызова."""

import json
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    DiaryAnalysisOperation, DiaryEntry, NutritionDraft, NutritionDraftOperation, NutritionDraftReceipt,
)
from natrium.services import diary
from natrium.services.nutrition import dishes
from natrium.services.nutrition.meals import scale_items

TTL = timedelta(minutes=30)


class Conflict(ValueError):
    pass


class CorrectionDraftMissing(ValueError):
    pass


class CorrectionDraftExpired(ValueError):
    pass


class InvalidPortion(ValueError):
    pass


class Draft(BaseModel):
    id: str
    version: int
    expires_at: str
    entry: diary.EntryWrite


def _view(row: NutritionDraft) -> Draft:
    return Draft(
        id=str(row.id), version=row.version, expires_at=row.expires_at.isoformat(),
        entry=diary.EntryWrite.model_validate(row.entry),
    )


def _uuid(value: str) -> UUID:
    return UUID(diary.normalize_entry_id(value))


async def _current(session: AsyncSession, user_id: int, now: datetime) -> NutritionDraft | None:
    row = await session.get(NutritionDraft, user_id, populate_existing=True)
    return row if row is not None and now < row.expires_at else None


async def _require(
    session: AsyncSession, user_id: int, now: datetime, draft_id: UUID, version: int | None = None,
) -> NutritionDraft:
    row = await _current(session, user_id, now)
    if row is None or row.id != draft_id or (version is not None and row.version != version):
        raise Conflict
    return row


async def active(session: AsyncSession, user_id: int, now: datetime) -> Draft | None:
    row = await _current(session, user_id, now)
    return _view(row) if row is not None else None


async def get(session: AsyncSession, user_id: int, now: datetime, draft_id: str) -> Draft:
    return _view(await _require(session, user_id, now, _uuid(draft_id)))


async def for_correction(
    session: AsyncSession, user_id: int, now: datetime, draft_id: str, version: int,
) -> Draft:
    row = await session.get(NutritionDraft, user_id, populate_existing=True)
    if row is None or row.id != _uuid(draft_id):
        raise CorrectionDraftMissing
    if now >= row.expires_at:
        raise CorrectionDraftExpired
    if row.version != version:
        raise Conflict
    return _view(row)


async def require_unused_correction(session: AsyncSession, user_id: int, operation_id: str) -> None:
    key = (user_id, _uuid(operation_id))
    if (await session.get(NutritionDraftOperation, key) is not None
            or await session.get(DiaryAnalysisOperation, key) is not None):
        raise Conflict


async def _operation(
    session: AsyncSession, user_id: int, operation_id: str, *parts,
) -> tuple[NutritionDraftOperation, bool]:
    operation_id = _uuid(operation_id)
    fingerprint = sha256(json.dumps(parts, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    record = await session.get(NutritionDraftOperation, (user_id, operation_id), populate_existing=True)
    if record is None:
        return NutritionDraftOperation(user_id=user_id, operation_id=operation_id, fingerprint=fingerprint), False
    if record.fingerprint != fingerprint:
        raise Conflict
    return record, True


def _record(session: AsyncSession, operation: NutritionDraftOperation, draft_id: UUID) -> None:
    operation.draft_id = draft_id
    session.add(operation)


async def create(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str, entry: diary.EntryWrite,
) -> Draft:
    if entry.revision is None:
        raise ValueError("Укажите версию записи")
    if entry.revision > 0:
        return await create_existing(session, user_id, now, operation_id, entry.id, entry.revision)
    if entry.items is None:
        raise ValueError("Укажите состав блюда")
    return await _create(session, user_id, now, operation_id, entry.id, 0, entry)


async def create_existing(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str, entry_id: str, revision: int,
) -> Draft:
    if revision < 1:
        raise ValueError("Укажите версию сохранённой записи")
    return await _create(session, user_id, now, operation_id, entry_id, revision)


async def _create(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str,
    entry_id: str, revision: int, entry: diary.EntryWrite | None = None,
) -> Draft:
    entry_key = _uuid(entry_id)
    operation, replay = await _operation(
        session, user_id, operation_id, "create", str(entry_key), revision,
        entry.model_dump(mode="json") if entry is not None else None,
    )
    if replay:
        return _view(await _require(session, user_id, now, operation.draft_id, 1))

    row = await _available_row(session, user_id, now)
    original = await session.get(DiaryEntry, (user_id, entry_key), populate_existing=True)
    if (original.revision if original else 0) != revision:
        raise diary.EntryConflict
    if original is not None:
        entries = await diary.list_entries(session, user_id, entry_id=entry_key)
        entry = entries[0]
    assert entry is not None
    return await _store(
        session, user_id, now, operation, row, entry, original.created_at if original is not None else None,
    )


async def repeat(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str, *,
    source: Literal["dish", "entry"], source_id: str, version: int,
    date: str, meal: diary.Meal, grams: float,
) -> Draft:
    key = _uuid(source_id)
    operation, replay = await _operation(
        session, user_id, operation_id, "repeat", source, str(key), version, date, meal, grams,
    )
    if replay:
        return _view(await _require(session, user_id, now, operation.draft_id, 1))

    if source == "dish":
        dish = await dishes.get(session, user_id, key)
        if dish.version != version:
            raise dishes.Conflict
        name, items = dish.name, dish.items
    else:
        entries = await diary.list_entries(session, user_id, entry_id=key)
        if not entries:
            raise dishes.NotFound
        original = entries[0]
        if original.revision != version:
            raise diary.EntryConflict
        name, items = original.name, original.items

    row = await _available_row(session, user_id, now)
    try:
        scaled = scale_items(items, grams)
    except ValueError as error:
        raise InvalidPortion from error
    copied = [item.model_copy(update={"id": str(uuid4())}) for item in scaled]
    food = diary.make_food(name, copied)
    entry = diary.EntryWrite(
        **food.model_dump(), id=str(uuid4()), date=date, meal=meal, revision=0,
    )
    return await _store(session, user_id, now, operation, row, entry, None)


async def _available_row(session: AsyncSession, user_id: int, now: datetime) -> NutritionDraft | None:
    row = await session.get(NutritionDraft, user_id, populate_existing=True)
    if row is not None and now < row.expires_at:
        raise Conflict
    return row


async def _store(
    session: AsyncSession, user_id: int, now: datetime, operation: NutritionDraftOperation,
    row: NutritionDraft | None, entry: diary.EntryWrite, original_created_at: datetime | None,
) -> Draft:
    if row is None:
        row = NutritionDraft(user_id=user_id)
        session.add(row)
    row.id = uuid4()
    row.version = 1
    row.expires_at = now + TTL
    row.entry = entry.model_dump(mode="json")
    row.original_created_at = original_created_at
    _record(session, operation, row.id)
    await session.flush()
    return _view(row)


async def patch(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str,
    draft_id: str, version: int, entry: diary.EntryWrite,
) -> Draft:
    key = _uuid(draft_id)
    operation, replay = await _operation(
        session, user_id, operation_id, "patch", str(key), version, entry.model_dump(mode="json"),
    )
    row = await _require(session, user_id, now, key, version + 1 if replay else version)
    if replay:
        return _view(row)
    current = _view(row).entry
    if entry.id != current.id or entry.revision != current.revision or entry.items is None:
        raise Conflict
    row.entry = entry.model_dump(mode="json")
    row.version += 1
    row.expires_at = now + TTL
    _record(session, operation, key)
    await session.flush()
    return _view(row)


async def cancel(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str, draft_id: str, version: int,
) -> None:
    key = _uuid(draft_id)
    operation, replay = await _operation(session, user_id, operation_id, "cancel", str(key), version)
    if not replay:
        await session.delete(await _require(session, user_id, now, key, version))
        _record(session, operation, key)
        await session.flush()


async def confirm(
    session: AsyncSession, user_id: int, now: datetime, operation_id: str, draft_id: str, version: int,
) -> str:
    key = _uuid(draft_id)
    operation, replay = await _operation(session, user_id, operation_id, "confirm", str(key), version)
    receipt = await session.get(NutritionDraftReceipt, (user_id, key), populate_existing=True)
    if receipt is not None:
        if receipt.version != version:
            raise Conflict
        if not replay:
            _record(session, operation, key)
            await session.flush()
        return str(receipt.entry_id)

    row = await _require(session, user_id, now, key, version)
    entry = _view(row).entry
    if row.original_created_at is not None:
        original = await session.get(DiaryEntry, (user_id, _uuid(entry.id)), populate_existing=True)
        if original is None or original.created_at != row.original_created_at:
            raise diary.EntryConflict

    saved = await diary.save_entry(session, user_id, entry)
    session.add(NutritionDraftReceipt(
        user_id=user_id, draft_id=key, version=version, entry_id=_uuid(saved.id),
    ))
    await session.delete(row)
    _record(session, operation, key)
    await session.flush()
    return saved.id
