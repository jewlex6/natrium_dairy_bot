"""Доступ без срока в 28 дней: бессрочные периоды, снятие вручную, контакт администратора."""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

# Тексты, которых больше нет в реестрах.
UNUSED_KEYS = ("access.contact_line", "trainer.access_contact", "survey.done.no_contact")

# Пересекающиеся и смежные периоды человека (прежние «продления») — один период с общим концом.
MERGE_PERIODS = """
    WITH marked AS (
        SELECT id, user_id, starts_at, ends_at, CASE WHEN starts_at <= max(ends_at) OVER (
            PARTITION BY user_id ORDER BY starts_at, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) THEN 0 ELSE 1 END AS opens
        FROM access_periods
    ), grouped AS (
        SELECT *, sum(opens) OVER (PARTITION BY user_id ORDER BY starts_at, id) AS chain FROM marked
    ), merged AS (
        SELECT id, first_value(id) OVER (PARTITION BY user_id, chain ORDER BY starts_at, id) AS keep_id,
               max(ends_at) OVER (PARTITION BY user_id, chain) AS chain_end
        FROM grouped
    ), extended AS (
        UPDATE access_periods p SET ends_at = m.chain_end FROM merged m WHERE p.id = m.id AND m.id = m.keep_id
    )
    DELETE FROM access_periods p USING merged m WHERE p.id = m.id AND m.id <> m.keep_id
"""


def upgrade() -> None:
    op.add_column("access_periods", sa.Column("removed_at", sa.DateTime(timezone=True)))
    op.add_column("access_periods", sa.Column("removed_by_admin_id", sa.Integer()))
    op.add_column("access_periods", sa.Column("expiry_notified_at", sa.DateTime(timezone=True)))
    op.create_foreign_key(
        op.f("fk_access_periods_removed_by_admin_id_admin_users"), "access_periods", "admin_users",
        ["removed_by_admin_id"], ["id"], ondelete="SET NULL")
    for name in ("positive_length", "days_range", "kind"):
        op.drop_constraint(op.f(f"ck_access_periods_{name}"), "access_periods", type_="check")
    op.drop_constraint(op.f("uq_access_periods_request_key"), "access_periods", type_="unique")
    for column in ("days", "kind", "request_key"):
        op.drop_column("access_periods", column)
    op.alter_column("access_periods", "ends_at", nullable=True)
    op.execute(MERGE_PERIODS)
    op.create_check_constraint(
        op.f("ck_access_periods_ends_after_start"), "access_periods", "ends_at >= starts_at")
    op.create_index("uq_access_periods_user_open", "access_periods", ["user_id"], unique=True,
                    postgresql_where=sa.text("ends_at IS NULL"))
    # О давних окончаниях бот не пишет.
    op.execute("UPDATE access_periods SET expiry_notified_at = ends_at WHERE ends_at <= now()")

    op.create_table(
        "contact_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("admin_username", sa.String(32)),
        sa.CheckConstraint("id = 1", name=op.f("ck_contact_settings_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contact_settings")),
    )
    op.execute(sa.text("DELETE FROM bot_texts WHERE key IN :keys").bindparams(
        sa.bindparam("keys", UNUSED_KEYS, expanding=True)))


def downgrade() -> None:
    """Бессрочный доступ получает год; снятие вручную и слитые продления не восстанавливаются."""
    op.drop_table("contact_settings")
    op.drop_index("uq_access_periods_user_open", table_name="access_periods")
    op.drop_constraint(op.f("ck_access_periods_ends_after_start"), "access_periods", type_="check")
    op.execute("DELETE FROM access_periods WHERE ends_at = starts_at")
    op.execute("""
        UPDATE access_periods SET ends_at = greatest(now(), starts_at) + interval '365 days' WHERE ends_at IS NULL
    """)
    op.alter_column("access_periods", "ends_at", nullable=False)
    op.add_column("access_periods", sa.Column("days", sa.Integer()))
    op.add_column("access_periods", sa.Column("kind", sa.String(16)))
    op.add_column("access_periods", sa.Column("request_key", sa.String(64)))
    op.execute("""
        UPDATE access_periods SET kind = 'grant', request_key = 'migrated-access-' || id,
            days = least(365, greatest(1, ceil(extract(epoch FROM ends_at - starts_at) / 86400)))
    """)
    for column in ("days", "kind", "request_key"):
        op.alter_column("access_periods", column, nullable=False)
    op.create_unique_constraint(op.f("uq_access_periods_request_key"), "access_periods", ["request_key"])
    op.create_check_constraint(op.f("ck_access_periods_positive_length"), "access_periods", "ends_at > starts_at")
    op.create_check_constraint(op.f("ck_access_periods_days_range"), "access_periods", "days BETWEEN 1 AND 365")
    op.create_check_constraint(
        op.f("ck_access_periods_kind"), "access_periods", "kind IN ('grant', 'extend', 'renew')")
    op.drop_constraint(
        op.f("fk_access_periods_removed_by_admin_id_admin_users"), "access_periods", type_="foreignkey")
    for column in ("removed_at", "removed_by_admin_id", "expiry_notified_at"):
        op.drop_column("access_periods", column)
