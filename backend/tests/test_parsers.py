from mtg_oracle.collectors import mtgjson, ptax, scryfall


def test_scryfall_price_rows_skip_missing_prices():
    card = {"id": "c1", "prices": {"usd": "1.50", "usd_foil": None, "eur": "1.20", "tix": "0.03"}}
    assert scryfall.price_rows(card, "2026-11-30") == [
        ("2026-11-30", "c1", "scryfall", "market", "normal", "USD", "1.50"),
        ("2026-11-30", "c1", "scryfall", "market", "normal", "EUR", "1.20"),
    ]


def test_scryfall_card_row_reads_double_faced_card_from_first_face():
    card = {
        "id": "c1", "name": "Front // Back", "set": "abc", "collector_number": "1",
        "rarity": "rare", "card_faces": [
            {"oracle_id": "o1", "type_line": "Creature", "mana_cost": "{1}{G}"},
            {"type_line": "Land", "mana_cost": ""},
        ],
    }
    row = dict(zip(scryfall.CARD_COLUMNS, scryfall.card_row(card)))
    assert row["oracle_id"] == "o1"
    assert row["type_line"] == "Creature"
    assert row["mana_cost"] == "{1}{G}"


def test_scryfall_paper_filter():
    assert scryfall.is_paper({"games": ["arena", "paper"]})
    assert not scryfall.is_paper({"games": ["arena", "mtgo"]})


def test_mtgjson_price_rows_flatten_paper_only():
    entry = {
        "paper": {
            "tcgplayer": {
                "currency": "USD",
                "retail": {"normal": {"2026-11-29": 2.0, "2026-11-30": 2.5}},
                "buylist": {"foil": {"2026-11-30": 1.0}},
            },
        },
        "mtgo": {"cardhoarder": {"currency": "USD", "retail": {"normal": {"2026-11-30": 0.1}}}},
    }
    assert sorted(mtgjson.price_rows("s1", entry)) == [
        ("2026-11-29", "s1", "tcgplayer", "retail", "normal", "USD", 2.0),
        ("2026-11-30", "s1", "tcgplayer", "buylist", "foil", "USD", 1.0),
        ("2026-11-30", "s1", "tcgplayer", "retail", "normal", "USD", 2.5),
    ]


def test_mtgjson_identifier_rows_skip_cards_without_scryfall_id():
    entries = iter([("u1", {"identifiers": {"scryfallId": "s1"}}), ("u2", {"identifiers": {}})])
    assert list(mtgjson.identifier_rows(entries)) == [("u1", "s1")]


def test_ptax_keeps_last_quote_of_each_day():
    payload = {"value": [
        {"cotacaoCompra": 5.31, "cotacaoVenda": 5.32, "dataHoraCotacao": "2026-11-27 13:04:29.1"},
        {"cotacaoCompra": 5.30, "cotacaoVenda": 5.31, "dataHoraCotacao": "2026-11-27 10:01:00.0"},
        {"cotacaoCompra": 5.35, "cotacaoVenda": 5.36, "dataHoraCotacao": "2026-11-26 13:05:00.0"},
    ]}
    assert ptax.rate_rows(payload) == [
        ("2026-11-26", "USD", "BRL", "ptax", 5.35, 5.36),
        ("2026-11-27", "USD", "BRL", "ptax", 5.31, 5.32),
    ]
