"""New releases and precons as spike signals.

A *synergy source* is something that can create demand for existing cards:
- a newly spoiled commander (a legendary creature printed for the first time), or
- an announced precon with a known theme whose commanders are not spoiled yet.

Each source has a profile (creature types, keywords and themes it cares about), a
color identity, and an active window: from the day it became public until 30 days
after release. Existing cards that fit a source get synergy counts for those days.

Announced reprints work the other way: a card about to be reprinted (above all in
a precon) is less likely to spike.
"""

import re
import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from importlib import resources
from pathlib import Path

import numpy as np
import pandas as pd

EFFECT_DAYS_AFTER_RELEASE = 30
RECENT_REPRINT_DAYS = 30
EXCLUDED_SET_TYPES = {"token", "memorabilia", "minigame", "alchemy", "treasure_chest"}
# Un-sets and similar: their commanders are rarely legal, so they create no demand.
NO_COMMANDER_SET_TYPES = EXCLUDED_SET_TYPES | {"funny"}
# Products printed in enough volume for a reprint to push prices down. Promos,
# Secret Lairs and similar small runs barely add supply.
REPRINT_SET_TYPES = {"expansion", "commander", "masters", "draft_innovation", "core", "starter"}
SYNERGY_KINDS = ("tribal", "keyword", "theme")

# Theme name -> (pattern for a commander that *cares* about it,
#                pattern for a card that *contributes* to it).
# Both are searched in lowercase rules text with the card's own name removed.
THEMES: dict[str, tuple[str, str]] = {
    "+1/+1 counters": (r"\+1/\+1 counters?", r"\+1/\+1 counters?"),
    "tokens": (r"\btokens?\b", r"\bcreates? [^.]*\btokens?\b"),
    "lifegain": (r"\b(?:gain|gains|gained) (?:\d+ |x |that much )?life\b",
                 r"\byou gain (?:\d+|x|that much) life\b|\blifelink\b"),
    "sacrifice": (r"\bsacrific", r"\bsacrifices? (?:a|an|another|one or more|x|two)\b"),
    "graveyard": (r"\bgraveyards?\b", r"from (?:your|a|any|their) graveyards?|cards? in your graveyard|\bmills?\b"),
    "artifacts": (r"\bartifacts?\b",
                  r"\bartifacts? (?:you control|spells?|enters?)\b|\bcreates? [^.]*\b(?:artifact|treasure|clue|food)\b"),
    "enchantments": (r"\benchantments?\b", r"\benchantments? (?:you control|spells?|enters?)\b|\bconstellation\b"),
    "instants and sorceries": (r"instant or sorcery|noncreature spells?", r"instant or sorcery|noncreature spells?"),
    "discard": (r"\bdiscards?\b", r"\bdiscards? (?:a|one|two|x|any number of|that many) cards?\b|\bmadness\b"),
    "mill": (r"\bmills?\b", r"\bmills?\b"),
    "lands": (r"\blandfall\b|\blands? (?:enters?|you control)\b|additional land",
              r"\blandfall\b|\badditional lands?\b|play lands? from|put (?:a|up to \w+) land cards? onto the battlefield"),
    "equipment": (r"\bequip(?:ment|ped)?\b", r"\bequip(?:ment|ped)?\b"),
    "auras": (r"\bauras?\b|\benchanted creature\b", r"\bauras?\b"),
    "vehicles": (r"\bvehicles?\b|\bcrew\b", r"\bvehicles?\b|\bcrew\b"),
    "treasure": (r"\btreasures?\b", r"\btreasures?\b"),
    "blood tokens": (r"\bblood tokens?\b", r"\bblood tokens?\b"),
    "monarch": (r"\bmonarch\b", r"\bmonarch\b"),
    "devotion": (r"\bdevotion\b", r"\bdevotion\b"),
    "blink": (r"exile [^.]*return (?:it|that card|them|those cards) to the battlefield",
              r"exile [^.]*return (?:it|that card|them|those cards) to the battlefield"),
    "extra cards drawn": (r"draws? (?:your second|two or more|an additional) cards?|second card each turn",
                          r"\bdraws? (?:two|three|x|that many|an additional) cards?\b"),
    "proliferate": (r"\bproliferate\b", r"\bproliferate\b"),
    # Not "creature or planeswalker you control": removal and generic text name planeswalkers
    # everywhere. Planeswalker cards themselves also count as contributing (see card_profile).
    "planeswalkers": (r"(?<!creature or )\bplaneswalkers? you control\b|\bloyalty abilit|\bplaneswalker spells?\b"
                      r"|\bplaneswalker types?\b|\bloyalty counters? on each planeswalker",
                      r"(?<!creature or )\bplaneswalkers? you control\b|\bloyalty abilit|\bloyalty counters?\b"),
}
_CARES_RX = {name: re.compile(cares) for name, (cares, _) in THEMES.items()}
_DOES_RX = {name: re.compile(does) for name, (_, does) in THEMES.items()}
MIN_VOCAB_CARDS = 3  # a creature type or keyword must appear on this many different cards
KEYWORD_STOPWORDS = {"ability"}

IRREGULAR_PLURALS = {
    "elf": "elves", "dwarf": "dwarves", "wolf": "wolves", "werewolf": "werewolves",
    "mouse": "mice", "fungus": "fungi", "ox": "oxen", "cyclops": "cyclopes", "thief": "thieves",
}
# Creature types that are also everyday words in rules text, or type-line debris.
TRIBE_STOPWORDS = {"time", "lord", "will", "child", "egg", "processor", "head", "army", "spawn",
                   "the", "new", "and/or", "of", "saga"}
COLOR_BITS = {"W": 1, "U": 2, "B": 4, "R": 8, "G": 16}


@dataclass(frozen=True)
class Profile:
    tribes: frozenset[str]  # lowercase creature types; "*" = changeling (every type)
    keywords: frozenset[str]  # lowercase keyword abilities
    themes: frozenset[str]


@dataclass(frozen=True)
class SynergySource:
    label: str  # e.g. "Captain Hanno Corolean (nau, Merfolk Regiment)"
    kind: str  # "commander" or "precon"
    colors: int  # color identity bits
    profile: Profile
    active_from: date
    active_until: date
    oracle_id: str | None = None  # a commander never counts as synergy with itself


@dataclass(frozen=True)
class Precon:
    name: str
    colors: str = ""
    commanders: tuple[str, ...] = ()
    tribes: tuple[str, ...] = ()
    themes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnnouncedRelease:
    name: str
    released_at: date
    announced_at: date
    confidence: str
    set_codes: tuple[str, ...] = ()
    precon_count: int = 0
    precons: tuple[Precon, ...] = ()
    source: str = ""


# ---------- text helpers ----------

def color_bits(colors) -> int:
    return sum(COLOR_BITS.get(c, 0) for c in (colors or []))


def subtypes(type_line: str | None) -> set[str]:
    """Creature types from a type line, all faces included."""
    found: set[str] = set()
    for face in (type_line or "").split(" // "):
        if "—" not in face:
            continue
        left, right = face.split("—", 1)
        if any(t in left for t in ("Creature", "Kindred", "Tribal")):
            found.update(right.split())
    return found


def plural_forms(tribe: str) -> set[str]:
    """Singular and plural spellings, capitalized as rules text writes creature types."""
    low = tribe.lower()
    forms = {low, low + "s", low + "es"}
    if low.endswith("y"):
        forms.add(low[:-1] + "ies")
    if low in IRREGULAR_PLURALS:
        forms.add(IRREGULAR_PLURALS[low])
    return {f[0].upper() + f[1:] for f in forms}


def strip_name(text: str | None, name: str) -> str:
    """Remove the card's own name, so 'Julian Bashir, Frontier Doctor' doesn't read as a Doctor theme."""
    if not text:
        return ""
    names = set()
    for part in name.replace('"', "").split(" // "):
        names.update({part, part.split(",")[0]})
    text = text.replace('"', "")
    for n in sorted(names, key=len, reverse=True):
        if len(n) >= 3:
            text = text.replace(n, "CARDNAME")
    return text


def strip_keyword_lines(text: str, keywords) -> str:
    """Drop lines that only list the card's own keywords ('Flying, haste'): having flying
    isn't caring about flying."""
    own = {k.lower() for k in keywords}
    kept = []
    for line in text.split("\n"):
        bare = re.sub(r"\([^)]*\)", "", line).strip().lower()
        items = [i.strip() for i in bare.split(",") if i.strip()]
        if items and all(i in own for i in items):
            continue
        kept.append(line)
    return "\n".join(kept)


def themes_in(text: str, patterns: dict[str, re.Pattern]) -> frozenset[str]:
    return frozenset(name for name, rx in patterns.items() if rx.search(text))


def tribe_vocabulary(cards: pd.DataFrame) -> set[str]:
    """Creature types on at least MIN_VOCAB_CARDS different cards."""
    seen: dict[str, set[str]] = {}
    for oracle_id, type_line in zip(cards["oracle_id"], cards["type_line"]):
        # Only real creatures: Kindred artifacts would add Equipment, Food, Treasure...
        if "Creature" not in (type_line or ""):
            continue
        for t in subtypes(type_line):
            if re.fullmatch(r"[A-Z][a-z'\-]+", t) and t.lower() not in TRIBE_STOPWORDS:
                seen.setdefault(t, set()).add(oracle_id)
    return {t for t, ids in seen.items() if len(ids) >= MIN_VOCAB_CARDS}


def keyword_vocabulary(cards: pd.DataFrame) -> set[str]:
    """Keyword abilities on at least MIN_VOCAB_CARDS different cards."""
    seen: dict[str, set[str]] = {}
    for oracle_id, keywords in zip(cards["oracle_id"], cards["keywords"]):
        for k in keywords:
            if len(k) > 2 and k.lower() not in KEYWORD_STOPWORDS:
                seen.setdefault(k.lower(), set()).add(oracle_id)
    return {k for k, ids in seen.items() if len(ids) >= MIN_VOCAB_CARDS}


def tribe_patterns(vocab) -> dict[str, re.Pattern]:
    """Case-sensitive: 'Merfolk you control' counts, the everyday word 'time' doesn't."""
    return {
        t.lower(): re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, plural_forms(t)))) + r")\b")
        for t in vocab
    }


def keyword_patterns(vocab) -> dict[str, re.Pattern]:
    return {k.lower(): re.compile(r"\b" + re.escape(k.lower()) + r"\b") for k in vocab}


# ---------- profiles ----------

def card_profile(name: str, type_line: str | None, oracle_text: str | None, keywords) -> Profile:
    """What an existing card *is*: its creature types, keywords and themes."""
    kw = frozenset(k.lower() for k in keywords or [])
    tribes = frozenset({"*"}) if "changeling" in kw else frozenset(t.lower() for t in subtypes(type_line))
    themes = themes_in(strip_name(oracle_text, name).lower(), _DOES_RX)
    if "Planeswalker" in (type_line or ""):
        themes |= {"planeswalkers"}
    return Profile(tribes, kw, themes)


def commander_profile(name: str, oracle_text: str | None, keywords,
                      tribe_rx: dict[str, re.Pattern], keyword_rx: dict[str, re.Pattern]) -> Profile:
    """What a commander *cares about*: types, keywords and themes its rules text mentions."""
    text = strip_keyword_lines(strip_name(oracle_text, name), keywords or [])
    lower = text.lower()
    return Profile(
        frozenset(t for t, rx in tribe_rx.items() if rx.search(text)),
        frozenset(k for k, rx in keyword_rx.items() if rx.search(lower)),
        themes_in(lower, _CARES_RX),
    )


def is_commander(type_line: str | None, oracle_text: str | None) -> bool:
    front = (type_line or "").split(" // ")[0]
    return ("Legendary" in front and "Creature" in front) or "can be your commander" in (oracle_text or "")


# ---------- announced releases ----------

def load_announcements(path: Path | None = None) -> list[AnnouncedRelease]:
    raw = path.read_bytes() if path else (
        resources.files("mtg_oracle.analysis").joinpath("announced_releases.toml").read_bytes())
    data = tomllib.loads(raw.decode("utf-8"))
    releases = []
    for r in data.get("release", []):
        precons = tuple(
            Precon(
                name=p["name"],
                colors=p.get("colors", ""),
                commanders=tuple(p.get("commanders", [])),
                tribes=tuple(p.get("tribes", [])),
                themes=tuple(p.get("themes", [])),
                keywords=tuple(p.get("keywords", [])),
            )
            for p in r.get("precon", [])
        )
        unknown = {t for p in precons for t in p.themes} - THEMES.keys()
        if unknown:
            raise ValueError(f"{r['name']}: unknown themes {sorted(unknown)}; use names from THEMES")
        releases.append(AnnouncedRelease(
            name=r["name"],
            released_at=r["released_at"],
            announced_at=r["announced_at"],
            confidence=r.get("confidence", "confirmed"),
            set_codes=tuple(r.get("set_codes", [])),
            precon_count=r.get("precon_count", len(precons)),
            precons=precons,
            source=r.get("source", ""),
        ))
    return releases


def _name_matches(card_name: str, announced: str) -> bool:
    card = card_name.replace('"', "").lower()
    wanted = announced.replace('"', "").lower()
    return card == wanted or card.startswith(wanted + ",") or card.startswith(wanted + " ") \
        or card.split(" // ")[0] == wanted


# ---------- synergy sources ----------

def synergy_sources(cards: pd.DataFrame, announcements: list[AnnouncedRelease],
                    start: date, end: date) -> list[SynergySource]:
    """New commanders and themed precons whose active window overlaps [start, end].

    cards: every paper printing, with columns id, oracle_id, name, set_code, set_type,
    type_line, oracle_text, keywords, color_identity, released_at, known_at.
    """
    tribe_rx = tribe_patterns(tribe_vocabulary(cards))
    keyword_rx = keyword_patterns(keyword_vocabulary(cards))

    first_release = cards.groupby("oracle_id")["released_at"].transform("min")
    new = cards[
        (cards["released_at"] == first_release)
        & ~cards["set_type"].isin(NO_COMMANDER_SET_TYPES)
        & np.array([is_commander(t, o) for t, o in zip(cards["type_line"], cards["oracle_text"])])
    ].sort_values("known_at").drop_duplicates("oracle_id")

    precon_of = {}  # commander name -> (precon, release)
    for release in announcements:
        if release.confidence != "confirmed":
            continue
        for p in release.precons:
            for name in p.commanders:
                precon_of[name] = (p, release)

    sources, spoiled = [], set()
    for row in new.itertuples(index=False):
        until = row.released_at + timedelta(days=EFFECT_DAYS_AFTER_RELEASE)
        if until < start or row.known_at > end:
            continue
        precon = next((pr for name, (pr, _) in precon_of.items() if _name_matches(row.name, name)), None)
        if precon:
            spoiled.add(precon.name)
        label = f"{row.name} ({row.set_code}{', ' + precon.name if precon else ''})"
        sources.append(SynergySource(
            label=label, kind="commander", colors=color_bits(row.color_identity),
            profile=commander_profile(row.name, row.oracle_text, row.keywords, tribe_rx, keyword_rx),
            active_from=row.known_at, active_until=until, oracle_id=row.oracle_id,
        ))

    # Themed precons count only until one of their commanders is spoiled;
    # after that the commander's real rules text speaks for the deck.
    for release in announcements:
        if release.confidence != "confirmed":
            continue
        until = release.released_at + timedelta(days=EFFECT_DAYS_AFTER_RELEASE)
        if until < start or release.announced_at > end:
            continue
        for p in release.precons:
            if p.name in spoiled or not (p.tribes or p.themes or p.keywords):
                continue
            sources.append(SynergySource(
                label=f"{p.name} precon ({release.name})", kind="precon", colors=color_bits(p.colors),
                profile=Profile(frozenset(t.lower() for t in p.tribes),
                                frozenset(k.lower() for k in p.keywords), frozenset(p.themes)),
                active_from=release.announced_at, active_until=until,
            ))
    return sources


def synergy_frames(days: pd.DatetimeIndex, universe: pd.DataFrame, sources: list[SynergySource]):
    """Count, per day and card, the active sources the card fits, by kind.

    universe: one row per scored printing (in column order of the price frames), with
    columns oracle_id, colors (bits), commander_legal (bool) and profile (Profile).
    Returns ({kind: array days × cards}, {card position: [(kind, source label, shared)]}) where
    the second item explains the last day.
    """
    n_days, n_cards = len(days), len(universe)
    counts = {k: np.zeros((n_days, n_cards), dtype=np.float32) for k in SYNERGY_KINDS}
    details: dict[int, list[tuple[str, str, list[str]]]] = {}

    index = {k: {} for k in SYNERGY_KINDS}
    changelings = []
    for pos, prof in enumerate(universe["profile"]):
        for t in prof.tribes:
            if t == "*":
                changelings.append(pos)
            else:
                index["tribal"].setdefault(t, []).append(pos)
        for k in prof.keywords:
            index["keyword"].setdefault(k, []).append(pos)
        for t in prof.themes:
            index["theme"].setdefault(t, []).append(pos)

    colors = universe["colors"].to_numpy()
    legal = universe["commander_legal"].to_numpy(dtype=bool)
    oracle = universe["oracle_id"].to_numpy()
    day_values = days.date
    last = n_days - 1

    for src in sources:
        active = np.array([src.active_from <= d <= src.active_until for d in day_values])
        if not active.any():
            continue
        eligible = legal & ((colors & ~src.colors) == 0) & (oracle != src.oracle_id)
        wanted = {"tribal": src.profile.tribes, "keyword": src.profile.keywords, "theme": src.profile.themes}
        for kind, items in wanted.items():
            matched: dict[int, list[str]] = {}
            for item in items:
                for pos in index[kind].get(item, ()):
                    matched.setdefault(pos, []).append(item)
            if kind == "tribal" and items:
                for pos in changelings:
                    matched.setdefault(pos, []).append("changeling")
            positions = np.array([p for p in matched if eligible[p]], dtype=int)
            if positions.size == 0:
                continue
            counts[kind][np.ix_(active, positions)] += 1
            if active[last]:
                for p in positions:
                    details.setdefault(int(p), []).append((kind, src.label, sorted(matched[p])))
    return counts, details


# ---------- reprints ----------

def reprint_frames(days: pd.DatetimeIndex, universe: pd.DataFrame, printings: pd.DataFrame):
    """Per day and card: announced reprint (any set / a commander set), recent reprint,
    printings known so far, and days since this printing's release.

    universe: id, oracle_id, released_at (column order of the price frames).
    printings: every paper printing with id, oracle_id, set_type, released_at, known_at.
    """
    n_days, n_cards = len(days), len(universe)
    day_values = np.array(days.date)
    upcoming = np.zeros((n_days, n_cards), dtype=np.float32)
    in_precon = np.zeros((n_days, n_cards), dtype=np.float32)
    recent = np.zeros((n_days, n_cards), dtype=np.float32)

    first_day = day_values[0]
    printings = printings[~printings["set_type"].isin(EXCLUDED_SET_TYPES)]
    by_oracle: dict[str, list[int]] = {}
    for pos, o in enumerate(universe["oracle_id"]):
        by_oracle.setdefault(o, []).append(pos)
    universe_ids = universe["id"].to_numpy()

    # Printings known before the window form the baseline count.
    known_before = printings[printings["known_at"] < first_day].groupby("oracle_id").size()
    n_printings = np.tile(
        universe["oracle_id"].map(known_before).fillna(0).to_numpy(dtype=np.float32), (n_days, 1))

    window_start = first_day - timedelta(days=RECENT_REPRINT_DAYS)
    changing = printings[(printings["known_at"] >= first_day) | (printings["released_at"] >= window_start)]
    for p in changing.itertuples(index=False):
        positions = [pos for pos in by_oracle.get(p.oracle_id, ()) if universe_ids[pos] != p.id]
        if p.known_at >= first_day:
            known_cols = by_oracle.get(p.oracle_id, ())
            if known_cols:
                n_printings[np.ix_(day_values >= p.known_at, known_cols)] += 1
        if not positions or p.set_type not in REPRINT_SET_TYPES:
            continue
        ann = (day_values >= p.known_at) & (day_values < p.released_at)
        rec = (day_values >= p.released_at) & (day_values < p.released_at + timedelta(days=RECENT_REPRINT_DAYS))
        if ann.any():
            upcoming[np.ix_(ann, positions)] = 1
            if p.set_type == "commander":
                in_precon[np.ix_(ann, positions)] = 1
        if rec.any():
            recent[np.ix_(rec, positions)] = 1

    released = pd.to_datetime(universe["released_at"]).to_numpy()
    age = (days.to_numpy()[:, None] - released[None, :]) / np.timedelta64(1, "D")
    days_since_release = np.clip(age, 0, None).astype(np.float32)
    return {
        "reprint_upcoming": upcoming,
        "reprint_in_precon": in_precon,
        "reprint_recent": recent,
        "n_printings": n_printings,
        "days_since_release": days_since_release,
    }
