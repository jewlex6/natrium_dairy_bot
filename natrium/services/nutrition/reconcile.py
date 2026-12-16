"""Read-only reconciliation of diary entries against their compatibility mirror."""

from sqlalchemy import text

_METRICS = ("kcal", "protein", "fat", "carbs")
_FIELDS = ("grams", *_METRICS)


def _diff(left: str, right: str) -> str:
    return (
        f"({left} IS NULL OR {right} IS NULL OR "
        f"abs({left} - {right}) > greatest(abs({left}), abs({right})) * 1e-12)"
    )


_RECONCILE = text(f"""
    WITH mirror AS (
        SELECT user_id, id, (data->>'date')::date AS day,
               (data->>'grams')::numeric AS grams,
               {", ".join(
                   f"(data->'per100'->>'{key}')::numeric * (data->>'grams')::numeric * 0.01 AS {key}"
                   for key in _METRICS
               )}
        FROM diary_entries
    ), composition AS (
        SELECT e.user_id, e.id, e.report_date AS day,
               count(i.id) AS item_count, sum(i.grams::text::numeric) AS grams,
               {", ".join(
                   f"sum((i.per100->>'{key}')::numeric * i.grams::text::numeric * 0.01) AS {key}"
                   for key in _METRICS
               )}
        FROM diary_entries e
        LEFT JOIN diary_entry_items i ON (e.user_id, e.id) = (i.user_id, i.entry_id)
        GROUP BY e.user_id, e.id, e.report_date
    ), by_day AS (
        SELECT b.user_id, b.day, count(*) AS before_count,
               count(*) FILTER (WHERE a.item_count > 0) AS after_count,
               sum(a.item_count) AS item_count,
               count(*) FILTER (
                   WHERE a.day IS DISTINCT FROM b.day OR a.item_count = 0
                   OR {" OR ".join(_diff(f"b.{key}", f"a.{key}") for key in _FIELDS)}
               ) AS differing_entries,
               {", ".join(f"sum({side}.{key}) AS {label}_{key}"
                          for side, label in (("b", "before"), ("a", "after")) for key in _FIELDS)}
        FROM mirror b JOIN composition a USING (user_id, id)
        GROUP BY b.user_id, b.day
    )
    SELECT *, (
        before_count <> after_count OR differing_entries <> 0
        OR {" OR ".join(_diff(f"before_{key}", f"after_{key}") for key in _FIELDS)}
    ) AS mismatch
    FROM by_day
    ORDER BY user_id, day
""")


def reconcile(connection):
    return connection.execute(_RECONCILE).mappings()


def describe_mismatch(row) -> str:
    values = ", ".join(f"{key} {row[f'before_{key}']} → {row[f'after_{key}']}" for key in _FIELDS)
    return (
        f"пользователь {row['user_id']}, {row['day']}, записи "
        f"{row['before_count']} → {row['after_count']}, расхождений {row['differing_entries']}, {values}"
    )
