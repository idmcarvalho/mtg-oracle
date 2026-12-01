"""Run log: records each collection step in collector_runs."""

import logging
from collections.abc import Callable
from uuid import UUID

import psycopg

log = logging.getLogger(__name__)


def run_step(conn: psycopg.Connection, run_id: UUID, step: str, action: Callable[[], int]) -> bool:
    """Run one step, logging it in collector_runs. Returns False if it failed; never raises."""
    step_id = conn.execute(
        "INSERT INTO collector_runs (run_id, step) VALUES (%s, %s) RETURNING id", (run_id, step)
    ).fetchone()[0]
    conn.commit()
    try:
        row_count = action()
    except Exception as error:
        conn.rollback()
        log.exception("step %s failed", step)
        conn.execute(
            "UPDATE collector_runs SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
            (f"{type(error).__name__}: {error}"[:2000], step_id),
        )
        conn.commit()
        return False
    conn.execute(
        "UPDATE collector_runs SET status = 'ok', row_count = %s, finished_at = now() WHERE id = %s",
        (row_count, step_id),
    )
    conn.commit()
    log.info("step %s: %d rows", step, row_count)
    return True


def latest_runs(conn: psycopg.Connection) -> list[tuple]:
    """Latest run of each step, plus when it last succeeded."""
    return conn.execute(
        """
        SELECT DISTINCT ON (step)
               step, status, row_count, started_at, finished_at, error,
               (SELECT max(finished_at) FROM collector_runs ok
                WHERE ok.step = r.step AND ok.status = 'ok') AS last_ok
        FROM collector_runs r
        ORDER BY step, started_at DESC
        """
    ).fetchall()
