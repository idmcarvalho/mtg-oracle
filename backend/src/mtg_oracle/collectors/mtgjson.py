"""MTGJSON: retail and buylist prices (TCGplayer, Card Kingdom, Cardmarket, ...).

AllPricesToday holds the latest day, AllPrices about the last 90 days.
Docs: https://mtgjson.com/data-models/price/
"""

import logging
import lzma
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import ijson
import psycopg

from mtg_oracle.collectors.scryfall import PRICE_COLUMNS, PRICE_KEY
from mtg_oracle.db import upsert
from mtg_oracle.http import download

log = logging.getLogger(__name__)

BASE_URL = "https://mtgjson.com/api/v5"
IDENTIFIERS_FILE = "AllIdentifiers.json.xz"
PRICES_TODAY_FILE = "AllPricesToday.json.xz"
PRICES_ALL_FILE = "AllPrices.json.xz"


def identifier_rows(entries: Iterator[tuple[str, dict]]) -> Iterator[tuple[str, str]]:
    for uuid, card in entries:
        scryfall_id = (card.get("identifiers") or {}).get("scryfallId")
        if scryfall_id:
            yield uuid, scryfall_id


def price_rows(scryfall_id: str, entry: dict) -> Iterator[tuple]:
    """Flatten one card's paper prices into prices-table rows. MTGO prices are skipped."""
    for provider, data in (entry.get("paper") or {}).items():
        currency = data.get("currency")
        if not currency:
            continue
        for price_type in ("retail", "buylist"):
            for finish, series in (data.get(price_type) or {}).items():
                for day, price in series.items():
                    if price is not None:
                        yield (day, scryfall_id, provider, price_type, finish, currency, price)


def _fetch(client: httpx.Client, raw_dir: Path, today: date, name: str) -> Path:
    return download(client, f"{BASE_URL}/{name}", raw_dir / "mtgjson" / today.isoformat() / name)


def _entries(path: Path) -> Iterator[tuple[str, dict]]:
    with lzma.open(path, "rb") as f:
        yield from ijson.kvitems(f, "data")


def collect_identifiers(
    conn: psycopg.Connection, client: httpx.Client, raw_dir: Path, today: date
) -> int:
    path = _fetch(client, raw_dir, today, IDENTIFIERS_FILE)
    rows = identifier_rows(_entries(path))
    return upsert(conn, "card_identifiers", ("mtgjson_uuid", "scryfall_id"), ("mtgjson_uuid",), rows)


def collect_prices(
    conn: psycopg.Connection, client: httpx.Client, raw_dir: Path, today: date, *, history: bool = False
) -> int:
    """Load today's prices, or with history=True the ~90 days MTGJSON keeps (a large download)."""
    mapping = {
        str(uuid): str(scryfall_id)
        for uuid, scryfall_id in conn.execute("SELECT mtgjson_uuid, scryfall_id FROM card_identifiers")
    }
    if not mapping:
        raise RuntimeError("card_identifiers is empty: run `mtg-oracle collect ids` first")

    path = _fetch(client, raw_dir, today, PRICES_ALL_FILE if history else PRICES_TODAY_FILE)
    unmapped = 0

    def rows() -> Iterator[tuple]:
        nonlocal unmapped
        for uuid, entry in _entries(path):
            scryfall_id = mapping.get(uuid)
            if scryfall_id is None:
                unmapped += 1
                continue
            yield from price_rows(scryfall_id, entry)

    total = upsert(conn, "prices", PRICE_COLUMNS, PRICE_KEY, rows())
    if unmapped:
        log.warning("skipped %d MTGJSON cards with no Scryfall id mapping", unmapped)
    return total
