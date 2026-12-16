"""Перенос исторических записей в состав блюда, без перезаписи JSON."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from natrium.services.nutrition.reconcile import describe_mismatch, reconcile

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

BATCH_SIZE = 1000
_PENDING_INDEX = "ix_diary_entries_0012_pending"
_REPORT_INDEX = "ix_diary_entries_user_id_report_date_id"
_BATCH = sa.text("""
    WITH batch AS (
        SELECT user_id, id, data
        FROM diary_entries
        WHERE report_date IS NULL
        ORDER BY user_id, id
        LIMIT :batch_size
        FOR UPDATE
    ), copied AS (
        INSERT INTO diary_entry_items (user_id, entry_id, id, position, name, grams, per100, source, estimated)
        SELECT user_id, id, gen_random_uuid(), 0, data->>'name', (data->>'grams')::double precision,
               data->'per100', 'legacy', false
        FROM batch
        RETURNING user_id, entry_id
    )
    UPDATE diary_entries AS e
    SET report_date = (b.data->>'date')::date
    FROM batch b JOIN copied c ON (b.user_id, b.id) = (c.user_id, c.entry_id)
    WHERE (e.user_id, e.id) = (b.user_id, b.id)
""")


def backfill_batch(connection, batch_size: int = BATCH_SIZE) -> int:
    """Atomically copy a batch. A completed batch is skipped on retry."""
    return connection.execute(_BATCH, {"batch_size": batch_size}).rowcount


def expand_schema() -> None:
    op.add_column("diary_entries", sa.Column("report_date", sa.Date()))
    op.add_column("diary_entries", sa.Column("revision", sa.BigInteger(), server_default=sa.text("1"), nullable=False))
    for name in ("created_at", "updated_at"):
        op.add_column("diary_entries", sa.Column(
            name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False,
        ))
    op.create_check_constraint(op.f("ck_diary_entries_positive_revision"), "diary_entries", "revision >= 1")
    op.create_table(
        "diary_entry_items",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("grams", sa.Float(53), nullable=False),
        sa.Column("per100", JSONB(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("estimated", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "entry_id", "id", name=op.f("pk_diary_entry_items")),
        sa.ForeignKeyConstraint(
            ["user_id", "entry_id"], ["diary_entries.user_id", "diary_entries.id"],
            name=op.f("fk_diary_entry_items_user_id_diary_entries"), ondelete="CASCADE",
        ),
        sa.UniqueConstraint("user_id", "entry_id", "position",
                            name=op.f("uq_diary_entry_items_user_id_entry_id_position")),
        sa.CheckConstraint("position >= 0 AND position < 15", name=op.f("ck_diary_entry_items_valid_position")),
        sa.CheckConstraint("grams > 0 AND grams <= 100000", name=op.f("ck_diary_entry_items_valid_grams")),
        sa.CheckConstraint("source IN ('manual', 'ai', 'legacy')", name=op.f("ck_diary_entry_items_valid_source")),
    )
    op.create_index(_PENDING_INDEX, "diary_entries", ["user_id", "id"],
                    postgresql_where=sa.text("report_date IS NULL"))


def verify(connection) -> None:
    failures = 0
    examples = []
    for row in reconcile(connection):
        if row["mismatch"]:
            failures += 1
            if len(examples) < 10:
                examples.append(describe_mismatch(row))
    if failures:
        raise RuntimeError(f"Сверка переноса дневника: групп с расхождениями {failures}. " + " | ".join(examples))


def finish_schema() -> None:
    op.alter_column("diary_entries", "report_date", nullable=False)
    op.drop_index(_PENDING_INDEX, table_name="diary_entries")
    op.create_index(_REPORT_INDEX, "diary_entries", ["user_id", "report_date", "id"])


def upgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Миграция 0012 требует подключения к PostgreSQL для проверки переноса")
    expand_schema()
    connection = op.get_bind()
    while backfill_batch(connection):
        pass
    verify(connection)
    finish_schema()


def downgrade() -> None:
    op.drop_table("diary_entry_items")
    op.drop_index(_REPORT_INDEX, table_name="diary_entries")
    op.drop_constraint(op.f("ck_diary_entries_positive_revision"), "diary_entries", type_="check")
    for name in ("updated_at", "created_at", "revision", "report_date"):
        op.drop_column("diary_entries", name)
