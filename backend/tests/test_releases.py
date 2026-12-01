from datetime import date

import numpy as np
import pandas as pd
import pytest

from mtg_oracle.analysis import releases as r


def test_subtypes_reads_creature_faces_only():
    assert r.subtypes("Legendary Creature — Merfolk Wizard") == {"Merfolk", "Wizard"}
    assert r.subtypes("Instant // Creature — Elf") == {"Elf"}
    assert r.subtypes("Artifact — Equipment") == set()


def test_plural_forms_are_capitalized_and_cover_irregulars():
    assert {"Elf", "Elves"} <= r.plural_forms("Elf")
    assert {"Fairy", "Fairies"} <= r.plural_forms("Fairy")


def test_strip_name_removes_full_and_short_name():
    text = "Whenever Julian Bashir attacks, Julian Bashir, Frontier Doctor gains lifelink."
    assert "Doctor" not in r.strip_name(text, "Julian Bashir, Frontier Doctor")


def test_strip_keyword_lines_keeps_lines_that_care_about_keywords():
    text = "Flying, haste (This creature can attack right away.)\nCreatures you control gain flying."
    assert r.strip_keyword_lines(text, ["Flying", "Haste"]) == "Creatures you control gain flying."


def test_card_profile_needs_card_to_contribute_to_theme():
    fetchland = r.card_profile("Evolving Wilds", "Land", "{T}, Sacrifice Evolving Wilds: Search...", [])
    altar = r.card_profile("Ashnod's Altar", "Artifact", "Sacrifice a creature: Add {C}{C}.", [])
    assert "sacrifice" not in fetchland.themes
    assert "sacrifice" in altar.themes


def test_planeswalker_theme_ignores_removal_text():
    tam = r.commander_profile("Tam, the Possibility", "Planeswalker spells you cast cost {1} less to cast.",
                              [], {}, {})
    edgar = r.commander_profile("Edgar", "Whenever another creature or planeswalker you control dies, "
                                "you gain 1 life.", [], {}, {})
    bolas = r.card_profile("Nicol Bolas, Dragon-God", "Legendary Planeswalker — Bolas",
                           "Nicol Bolas, Dragon-God has all loyalty abilities of all other planeswalkers "
                           "on the battlefield.", [])
    assert "planeswalkers" in tam.themes
    assert "planeswalkers" not in edgar.themes
    assert "planeswalkers" in bolas.themes


def test_changeling_has_every_creature_type():
    assert r.card_profile("Realmwalker", "Creature — Shapeshifter", "", ["Changeling"]).tribes == {"*"}


def test_commander_profile_is_case_sensitive_for_tribes():
    tribe_rx = r.tribe_patterns({"Merfolk", "Lord"})
    keyword_rx = r.keyword_patterns({"flying"})
    p = r.commander_profile("Captain Hanno", "Flying\nOther Merfolk you control get +1/+1 each time.",
                            ["Flying"], tribe_rx, keyword_rx)
    assert p.tribes == {"merfolk"}
    assert p.keywords == set()  # its own "Flying" line doesn't mean it cares about flying


def test_default_announcements_file_parses():
    releases = r.load_announcements()
    nauctis = next(x for x in releases if x.name.startswith("Nauctis"))
    assert nauctis.released_at == date(2027, 2, 5)
    assert any(p.tribes == ("Merfolk",) for p in nauctis.precons)
    assert {x.confidence for x in releases} == {"confirmed", "speculated"}


def test_unknown_theme_in_announcements_is_rejected(tmp_path):
    path = tmp_path / "a.toml"
    path.write_text('[[release]]\nname="X"\nreleased_at=2027-01-01\nannounced_at=2026-12-01\n'
                    '[[release.precon]]\nname="P"\nthemes=["not a theme"]\n')
    with pytest.raises(ValueError, match="unknown themes"):
        r.load_announcements(path)


def _universe(rows):
    return pd.DataFrame(rows, columns=["id", "oracle_id", "colors", "commander_legal", "profile", "released_at"])


def test_synergy_frames_respects_colors_window_and_self():
    merfolk = r.Profile(frozenset({"merfolk"}), frozenset(), frozenset())
    universe = _universe([
        ("a", "oa", r.color_bits("U"), True, merfolk, date(2020, 1, 1)),   # fits
        ("b", "ob", r.color_bits("B"), True, merfolk, date(2020, 1, 1)),   # wrong colors
        ("c", "oc", r.color_bits("U"), False, merfolk, date(2020, 1, 1)),  # not commander-legal
        ("d", "cmd", r.color_bits("U"), True, merfolk, date(2020, 1, 1)),  # the commander itself
    ])
    source = r.SynergySource("Lord", "commander", r.color_bits("GWU"), merfolk,
                             date(2026, 11, 2), date(2026, 11, 3), oracle_id="cmd")
    days = pd.date_range("2026-11-01", "2026-11-03")
    counts, details = r.synergy_frames(days, universe, [source])
    assert counts["tribal"][:, 0].tolist() == [0, 1, 1]
    assert counts["tribal"][:, 1:].sum() == 0
    assert details == {0: [("tribal", "Lord", ["merfolk"])]}


def _cards(rows):
    cols = ["id", "oracle_id", "name", "set_code", "set_type", "type_line", "oracle_text",
            "keywords", "color_identity", "released_at", "known_at"]
    return pd.DataFrame(rows, columns=cols)


def test_themed_precon_is_replaced_once_its_commander_is_spoiled():
    precon = r.Precon("Merfolk Regiment", colors="GWU", commanders=("Captain Hanno",), tribes=("Merfolk",))
    release = r.AnnouncedRelease("Nauctis", date(2027, 2, 5), date(2026, 12, 1), "confirmed", precons=(precon,))
    filler = [(f"m{i}", f"om{i}", f"Merfolk {i}", "old", "expansion", "Creature — Merfolk", "", [], ["U"],
               date(2020, 1, 1), date(2020, 1, 1)) for i in range(3)]
    commander = ("h", "oh", "Captain Hanno, Tide Marshal", "nac", "commander",
                 "Legendary Creature — Merfolk Soldier", "Other Merfolk you control get +1/+1.", [],
                 ["G", "W", "U"], date(2027, 2, 5), date(2026, 12, 1))

    without = r.synergy_sources(_cards(filler), [release], date(2026, 12, 1), date(2026, 12, 1))
    assert [s.kind for s in without] == ["precon"]

    with_commander = r.synergy_sources(_cards([*filler, commander]), [release], date(2026, 12, 1), date(2026, 12, 1))
    assert [s.kind for s in with_commander] == ["commander"]
    assert "Merfolk Regiment" in with_commander[0].label
    assert with_commander[0].profile.tribes == {"merfolk"}


def test_reprint_frames_flag_announced_and_recent_reprints():
    universe = _universe([("old", "o1", 0, True, None, date(2015, 1, 1))])
    printings = pd.DataFrame([
        ("old", "o1", "expansion", date(2015, 1, 1), date(2014, 12, 15)),
        ("new", "o1", "commander", date(2026, 11, 3), date(2026, 11, 2)),
    ], columns=["id", "oracle_id", "set_type", "released_at", "known_at"])
    days = pd.date_range("2026-11-01", "2026-11-04")
    f = r.reprint_frames(days, universe, printings)
    assert f["reprint_upcoming"][:, 0].tolist() == [0, 1, 0, 0]
    assert f["reprint_in_precon"][:, 0].tolist() == [0, 1, 0, 0]
    assert f["reprint_recent"][:, 0].tolist() == [0, 0, 1, 1]
    assert f["n_printings"][:, 0].tolist() == [1, 2, 2, 2]
    assert np.all(f["days_since_release"][:, 0] > 4000)
