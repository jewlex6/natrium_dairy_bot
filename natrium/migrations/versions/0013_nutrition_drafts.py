"""Отделение общего черновика дневника от навигации чата."""

from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import JSONB

from natrium.services.diary import EntryWrite
from natrium.services.nutrition.meals import legacy_item

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_LEGACY = sa.table(
    "diary_drafts", sa.column("user_id", sa.BigInteger()), sa.column("data", JSONB()),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
_DRAFTS = sa.table(
    "nutrition_drafts", sa.column("user_id", sa.BigInteger()), sa.column("id", sa.Uuid()),
    sa.column("version", sa.BigInteger()), sa.column("entry", JSONB()),
    sa.column("expires_at", sa.DateTime(timezone=True)),
)


def _owner(table: str) -> tuple:
    return (
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"], name=op.f(f"fk_{table}_user_id_telegram_users"),
            ondelete="CASCADE",
        ),
    )


def _schema() -> None:
    op.create_table(
        "nutrition_drafts",
        *_owner("nutrition_drafts"),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry", JSONB(), nullable=False),
        sa.Column("original_created_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_nutrition_drafts")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_nutrition_drafts_positive_version")),
    )
    op.create_table(
        "nutrition_draft_operations",
        *_owner("nutrition_draft_operations"),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "operation_id", name=op.f("pk_nutrition_draft_operations")),
    )
    op.create_table(
        "nutrition_draft_receipts",
        *_owner("nutrition_draft_receipts"),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "draft_id", name=op.f("pk_nutrition_draft_receipts")),
    )


def _entry(data: dict) -> EntryWrite | None:
    try:
        entry = EntryWrite.model_validate(data.get("entry"))
        if entry.items is not None:
            return entry if entry.revision == 0 else None
        item = legacy_item(entry).model_copy(update={"source": "ai", "estimated": True})
        return EntryWrite(
            **entry.model_dump(exclude={"items", "revision"}), items=[item], revision=0,
        )
    except ValidationError:
        return None


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Миграция 0013 требует подключения к PostgreSQL для переноса черновиков")
    _schema()
    connection = op.get_bind()
    now = connection.scalar(sa.select(sa.func.now()))
    last_user_id = 0
    while True:
        rows = connection.execute(
            sa.select(_LEGACY).where(
                _LEGACY.c.user_id > last_user_id, _LEGACY.c.data["phase"].astext.is_distinct_from("home"),
            ).order_by(_LEGACY.c.user_id).limit(1000)
        ).all()
        if not rows:
            break
        for row in rows:
            expires_at = row.updated_at + timedelta(minutes=30)
            if isinstance(row.data, dict) and row.data.get("phase") in {"preview", "mass"} and now < expires_at:
                entry = _entry(row.data)
                if entry is not None:
                    connection.execute(_DRAFTS.insert().values(
                        user_id=row.user_id, id=uuid4(), version=1,
                        expires_at=expires_at, entry=entry.model_dump(mode="json"),
                    ))
            connection.execute(_LEGACY.update().where(_LEGACY.c.user_id == row.user_id).values(
                data={"phase": "home", "token": uuid4().hex, "legacy_notice": True}, updated_at=now,
            ))
        last_user_id = rows[-1].user_id


def downgrade() -> None:
    op.execute("""
        INSERT INTO diary_drafts (user_id, data, updated_at)
        SELECT user_id, jsonb_build_object(
            'phase', 'preview', 'token', replace(gen_random_uuid()::text, '-', ''), 'entry', entry
        ), expires_at - interval '30 minutes'
        FROM nutrition_drafts WHERE expires_at > now()
        ON CONFLICT (user_id) DO UPDATE SET data = EXCLUDED.data, updated_at = EXCLUDED.updated_at
    """)
    op.drop_table("nutrition_draft_receipts")
    op.drop_table("nutrition_draft_operations")
    op.drop_table("nutrition_drafts")
