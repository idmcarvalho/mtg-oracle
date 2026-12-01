from datetime import date

from mtg_oracle.retention import prune_raw


def make(path, name):
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_bytes(b"x")


def test_prune_removes_only_large_files_from_old_days(tmp_path):
    old = tmp_path / "scryfall" / "2026-11-01"
    recent = tmp_path / "scryfall" / "2026-11-25"
    old_mtgjson = tmp_path / "mtgjson" / "2026-11-01"
    make(old, "default-cards.jsonl.gz")
    make(old, "sets.json.gz")
    make(recent, "default-cards.jsonl.gz")
    make(old_mtgjson, "AllIdentifiers.json.xz")
    make(old_mtgjson, "AllPricesToday.json.xz")

    removed = prune_raw(tmp_path, keep_days=14, today=date(2026, 12, 1))

    assert sorted(p.name for p in removed) == ["AllIdentifiers.json.xz", "default-cards.jsonl.gz"]
    assert (old / "sets.json.gz").exists()
    assert (old_mtgjson / "AllPricesToday.json.xz").exists()
    assert (recent / "default-cards.jsonl.gz").exists()


def test_prune_removes_emptied_day_folders_and_ignores_other_folders(tmp_path):
    make(tmp_path / "mtgjson" / "2026-10-01", "AllPrices.json.xz")
    make(tmp_path / "mtgjson" / "notes", "AllPrices.json.xz")

    prune_raw(tmp_path, keep_days=14, today=date(2026, 12, 1))

    assert not (tmp_path / "mtgjson" / "2026-10-01").exists()
    assert (tmp_path / "mtgjson" / "notes" / "AllPrices.json.xz").exists()


def test_prune_missing_folder_is_a_no_op(tmp_path):
    assert prune_raw(tmp_path / "missing", keep_days=14, today=date(2026, 12, 1)) == []
