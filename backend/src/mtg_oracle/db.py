import logging
from collections.abc import Iterable, Sequence
from importlib import resources
from itertools import batched

import psycopg

log = logging.getLogger(__name__)


def connect(database_url: str) -> psycopg.Connection:
    return psycopg.connect(database_url)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply the SQL files in mtg_oracle/migrations that have not run yet, in name order."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    files = sorted(
        (f for f in resources.files("mtg_oracle.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    done = []
    for f in files:
        version = f.name.removesuffix(".sql")
        if version in applied:
            continue
        with conn.transaction():
            conn.execute(f.read_text())
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        log.info("applied migration %s", version)
        done.append(version)
    conn.commit()
    return done


def upsert(
    conn: psycopg.Connection,
    table: str,
    columns: Sequence[str],
    key: Sequence[str],
    rows: Iterable[Sequence],
    *,
    touch_updated_at: bool = False,
    batch_size: int = 100_000,
) -> int:
    """COPY rows into a temp staging table, then insert them into table, updating on key conflict.

    table and column names come from our own code, never from user input.
    """
    stage = f"stage_{table}"
    cols = ", ".join(columns)
    keys = ", ".join(key)
    updates = [f"{c} = EXCLUDED.{c}" for c in columns if c not in key]
    if touch_updated_at:
        updates.append("updated_at = now()")
    on_conflict = f"DO UPDATE SET {', '.join(updates)}" if updates else "DO NOTHING"

    conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS {stage} (LIKE {table} INCLUDING DEFAULTS)")
    total = 0
    for batch in batched(rows, batch_size):
        conn.execute(f"TRUNCATE {stage}")
        with conn.cursor().copy(f"COPY {stage} ({cols}) FROM STDIN") as copy:
            for row in batch:
                copy.write_row(row)
        conn.execute(
            f"INSERT INTO {table} ({cols})"
            f" SELECT DISTINCT ON ({keys}) {cols} FROM {stage}"
            f" ON CONFLICT ({keys}) {on_conflict}"
        )
        total += len(batch)
        log.info("%s: %d rows upserted so far", table, total)
    conn.commit()
    return total
