"""Scryfall: set calendar, card catalog and daily market prices.

API docs: https://scryfall.com/docs/api (requires a User-Agent and Accept header).
"""

import gzip
import json
import logging
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import ijson
import psycopg
from psycopg.types.json import Jsonb

from mtg_oracle.db import upsert
from mtg_oracle.http import download, fetch, save_json_bytes

log = logging.getLogger(__name__)

SETS_URL = "https://api.scryfall.com/sets"
BULK_URL = "https://api.scryfall.com/bulk-data/default-cards"

SET_COLUMNS = ("code", "name", "set_type", "released_at", "card_count", "parent_set_code", "digital")
CARD_COLUMNS = (
    "id", "oracle_id", "name", "set_code", "collector_number", "rarity", "type_line",
    "mana_cost", "cmc", "colors", "color_identity", "legalities", "edhrec_rank",
    "reserved", "released_at", "oracle_text", "keywords", "previewed_at",
)
PRICE_COLUMNS = ("day", "card_id", "source", "price_type", "finish", "currency", "price")
PRICE_KEY = ("card_id", "source", "price_type", "finish", "currency", "day")

# Scryfall price field -> (currency, finish). usd comes from TCGplayer, eur from Cardmarket.
PRICE_FIELDS = {
    "usd": ("USD", "normal"),
    "usd_foil": ("USD", "foil"),
    "usd_etched": ("USD", "etched"),
    "eur": ("EUR", "normal"),
    "eur_foil": ("EUR", "foil"),
    "eur_etched": ("EUR", "etched"),
}


def set_row(s: dict) -> tuple:
    return (
        s["code"],
        s["name"],
        s["set_type"],
        s.get("released_at"),
        s.get("card_count", 0),
        s.get("parent_set_code"),
        s.get("digital", False),
    )


def is_paper(card: dict) -> bool:
    return "paper" in card.get("games", [])


def card_row(c: dict) -> tuple:
    faces = c.get("card_faces") or [{}]
    return (
        c["id"],
        c.get("oracle_id") or faces[0].get("oracle_id"),
        c["name"],
        c["set"],
        c["collector_number"],
        c["rarity"],
        c.get("type_line") or faces[0].get("type_line"),
        c.get("mana_cost") if "mana_cost" in c else faces[0].get("mana_cost"),
        c.get("cmc"),
        c.get("colors"),
        c.get("color_identity", []),
        Jsonb(c.get("legalities", {})),
        c.get("edhrec_rank"),
        c.get("reserved", False),
        c.get("released_at"),
        oracle_text(c),
        c.get("keywords", []),
        (c.get("preview") or {}).get("previewed_at"),
    )


def oracle_text(c: dict) -> str | None:
    """Rules text; double-faced cards join their faces with a // line."""
    if "oracle_text" in c:
        return c["oracle_text"]
    texts = [f.get("oracle_text", "") for f in c.get("card_faces") or []]
    return "\n//\n".join(texts) if texts else None


def price_rows(c: dict, day: str) -> list[tuple]:
    prices = c.get("prices") or {}
    rows = []
    for field, (currency, finish) in PRICE_FIELDS.items():
        value = prices.get(field)
        if value is not None:
            rows.append((day, c["id"], "scryfall", "market", finish, currency, value))
    return rows


def _bulk_cards(client: httpx.Client, info: dict, day_dir: Path) -> Iterator[dict]:
    """Yield card objects from the bulk file: gzipped JSON Lines, or the older plain JSON array."""
    if jsonl_uri := info.get("jsonl_download_uri"):
        path = download(client, jsonl_uri, day_dir / "default-cards.jsonl.gz")
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)
    else:
        path = download(client, info["download_uri"], day_dir / "default-cards.json.gz", gzip_output=True)
        with gzip.open(path, "rb") as f:
            yield from ijson.items(f, "item")


def collect_sets(conn: psycopg.Connection, client: httpx.Client, raw_dir: Path, today: date) -> int:
    response = fetch(client, SETS_URL)
    save_json_bytes(response.content, raw_dir / "scryfall" / today.isoformat() / "sets.json.gz")
    rows = [set_row(s) for s in response.json()["data"]]
    return upsert(conn, "sets", SET_COLUMNS, ("code",), rows, touch_updated_at=True)


def collect_cards(
    conn: psycopg.Connection, client: httpx.Client, raw_dir: Path, today: date
) -> tuple[int, int]:
    """Download the default-cards bulk file, upsert paper cards and their prices for that day."""
    info = fetch(client, BULK_URL).json()
    day = info["updated_at"][:10]
    cards, prices = [], []
    for c in _bulk_cards(client, info, raw_dir / "scryfall" / today.isoformat()):
        if not is_paper(c):
            continue
        cards.append(card_row(c))
        prices.extend(price_rows(c, day))
    n_cards = upsert(conn, "cards", CARD_COLUMNS, ("id",), cards, touch_updated_at=True)
    n_prices = upsert(conn, "prices", PRICE_COLUMNS, PRICE_KEY, prices)
    return n_cards, n_prices
