"""Database integration tests.

They run only when TEST_DATABASE_URL points at a TimescaleDB server. Each test creates
its own temporary database there and drops it afterwards, so existing data is never touched.
"""

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from mtg_oracle import db, runs

ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def conn():
    name = f"mtg_oracle_test_{uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    try:
        with psycopg.connect(make_conninfo(ADMIN_URL, dbname=name)) as c:
            db.migrate(c)
            yield c
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_migrate_is_idempotent(conn):
    assert db.migrate(conn) == []
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == ["0001_market_data", "0002_collector_runs", "0003_card_details",
                        "0004_spike_predictions"]


def test_upsert_inserts_updates_and_dedups_within_a_batch(conn):
    cols = ("day", "base", "quote", "source", "buy", "sell")
    key = ("base", "quote", "source", "day")
    db.upsert(conn, "fx_rates", cols, key, [("2026-11-30", "USD", "BRL", "ptax", 5.5, 5.6)])
    db.upsert(conn, "fx_rates", cols, key, [
        ("2026-11-30", "USD", "BRL", "ptax", 5.7, 5.8),  # updates the existing row
        ("2026-12-01", "USD", "BRL", "ptax", 5.9, 6.0),
        ("2026-12-01", "USD", "BRL", "ptax", 5.9, 6.0),  # duplicate in the same batch
    ])
    rows = conn.execute("SELECT day::text, sell::float FROM fx_rates ORDER BY day").fetchall()
    assert rows == [("2026-11-30", 5.8), ("2026-12-01", 6.0)]


def test_upsert_handles_arrays_and_json(conn):
    from psycopg.types.json import Jsonb

    row = ("00000000-0000-0000-0000-000000000001", None, "Sol Ring", "cmm", "1", "uncommon",
           "Artifact", "{1}", 1, [], ["C"], Jsonb({"commander": "legal"}), 1, False, "2023-08-04",
           "{T}: Add {C}{C}.", [], None)
    from mtg_oracle.collectors.scryfall import CARD_COLUMNS
    db.upsert(conn, "cards", CARD_COLUMNS, ("id",), [row], touch_updated_at=True)
    name, identity, legal = conn.execute(
        "SELECT name, color_identity, legalities->>'commander' FROM cards").fetchone()
    assert (name, identity, legal) == ("Sol Ring", ["C"], "legal")


def test_run_step_records_success_and_failure(conn):
    run_id = uuid4()
    assert runs.run_step(conn, run_id, "good", lambda: 42) is True

    def broken():
        conn.execute("SELECT 1/0")  # also leaves the transaction aborted, like a failed load
        return 0

    assert runs.run_step(conn, run_id, "bad", broken) is False
    latest = {r[0]: r for r in runs.latest_runs(conn)}
    assert latest["good"][1:3] == ("ok", 42)
    assert latest["bad"][1] == "failed"
    assert "DivisionByZero" in latest["bad"][5]
    assert latest["bad"][6] is None  # never succeeded
