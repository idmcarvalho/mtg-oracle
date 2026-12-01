"""Loads the analysis inputs from the database."""

import io

import pandas as pd
import psycopg

CARD_QUERY = """
SELECT c.id::text AS id, c.oracle_id::text AS oracle_id, c.name, c.set_code, c.collector_number,
       s.set_type, c.rarity, c.type_line, c.oracle_text, c.keywords, c.color_identity,
       c.legalities->>'commander' AS commander, c.legalities->>'modern' AS modern,
       c.legalities->>'pauper' AS pauper, c.legalities->>'legacy' AS legacy,
       c.legalities->>'standard' AS standard,
       c.edhrec_rank, c.reserved, c.released_at, k.known_at
FROM cards c
JOIN card_known_at k ON k.card_id = c.id
LEFT JOIN sets s ON s.code = c.set_code
WHERE c.oracle_id IS NOT NULL AND c.released_at IS NOT NULL
"""


def load_cards(conn: psycopg.Connection) -> pd.DataFrame:
    cur = conn.execute(CARD_QUERY)
    cards = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    cards["keywords"] = cards["keywords"].map(lambda k: k or [])
    cards["color_identity"] = cards["color_identity"].map(lambda c: c or [])
    return cards


def load_prices(conn: psycopg.Connection, min_price: float) -> pd.DataFrame:
    """Normal-finish USD prices (TCGplayer retail, Card Kingdom retail and buylist) for every
    printing whose TCGplayer price reached min_price at least once.

    Columns: day, card_id, series ('tcg', 'ck', 'ck_buylist'), price.
    Uses COPY, which is much faster than fetching millions of rows one by one.
    """
    query = f"""
    COPY (
      SELECT p.day, p.card_id,
             CASE WHEN p.source = 'tcgplayer' THEN 'tcg'
                  WHEN p.price_type = 'retail' THEN 'ck' ELSE 'ck_buylist' END AS series,
             p.price
      FROM prices p
      WHERE p.finish = 'normal' AND p.currency = 'USD'
        AND ((p.source = 'tcgplayer' AND p.price_type = 'retail') OR p.source = 'cardkingdom')
        AND p.card_id IN (
          SELECT DISTINCT card_id FROM prices
          WHERE source = 'tcgplayer' AND price_type = 'retail' AND finish = 'normal'
            AND currency = 'USD' AND price >= {float(min_price)}
        )
    ) TO STDOUT WITH (FORMAT csv, HEADER)
    """
    buffer = io.BytesIO()
    with conn.cursor().copy(query) as copy:
        for chunk in copy:
            buffer.write(chunk)
    buffer.seek(0)
    prices = pd.read_csv(buffer, parse_dates=["day"], dtype={"card_id": str, "series": str, "price": "float32"})
    return prices
