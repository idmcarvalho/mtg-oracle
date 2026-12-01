"""Raw snapshot retention.

Small files with history we cannot get back (daily prices, sets) are kept forever.
Large catalog files are deleted after keep_days: their content is in the database
and the sources always serve the latest version.
"""

import logging
from datetime import date, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

LARGE_FILES = {
    "default-cards.jsonl.gz",  # Scryfall cards, ~80 MB/day
    "default-cards.json.gz",
    "AllIdentifiers.json.xz",  # MTGJSON id mapping, ~115 MB/day
    "AllPrices.json.xz",  # MTGJSON 90-day history, only used by backfill
}


def prune_raw(raw_dir: Path, keep_days: int, today: date) -> list[Path]:
    """Delete large files (and leftover .part files) from day folders older than keep_days."""
    cutoff = today - timedelta(days=keep_days)
    removed: list[Path] = []
    if not raw_dir.exists():
        return removed
    for day_dir in sorted(raw_dir.glob("*/*")):
        try:
            day = date.fromisoformat(day_dir.name)
        except ValueError:
            continue
        if day >= cutoff or not day_dir.is_dir():
            continue
        for f in day_dir.iterdir():
            if f.name in LARGE_FILES or f.name.endswith(".part"):
                f.unlink()
                removed.append(f)
        if not any(day_dir.iterdir()):
            day_dir.rmdir()
    if removed:
        log.info("pruned %d raw files older than %s", len(removed), cutoff)
    return removed
