# MTG Oracle: user guide

Last updated: 2026-12-01

This tutorial walks you through MTG Oracle step by step. By the end you will
have market data on your computer, collected every day, and you will know how
to:

1. see which cards are most likely to spike in the next two weeks, and why;
2. follow upcoming releases and precons, and the existing cards they can push up;
3. spot announced reprints that put a card's price at risk;
4. check the model against your own past purchases;
5. explore the prices yourself (USD, BRL, store buylists).

> MTG Oracle runs in the terminal for now. A web dashboard and alerts by email
> and Discord are coming; this guide grows as they arrive.

## Before you start

You need [Docker](https://docs.docker.com/get-docker/) and Python 3.12 or newer.

## Step 1: Start the database

From the project folder:

```sh
docker compose up -d --wait
```

This starts the database in the background. The daily schedule (Step 4) also
starts it by itself.

## Step 2: Install MTG Oracle

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/mtg-oracle migrate
```

`migrate` prepares the database. Run it again after each update to MTG Oracle.
It is safe to repeat.

## Step 3: Collect data

```sh
.venv/bin/mtg-oracle collect daily
.venv/bin/mtg-oracle backfill prices
```

`collect daily` takes about three minutes. It downloads every paper card and
set (including spoiled cards from upcoming sets), today's prices from TCGplayer,
Card Kingdom, Manapool and Cardmarket, and the official USD/BRL rate, then
scores today's spike candidates.

`backfill prices` loads the last ~90 days of prices. Run it once: it is a large
download and takes about half an hour. Spike prediction needs this history.

## Step 4: Collect every day automatically

From the project folder (one level above `backend`):

```sh
deploy/install-timer.sh
```

Collection now runs every day at 11:30 UTC (08:30 in Brasília). If your
computer was off at that time, it runs as soon as you log in.

Check how the latest runs went:

```sh
backend/.venv/bin/mtg-oracle status
```

```
step             status        rows  started (UTC)     last ok (UTC)
cards            ok          412656  2026-12-01 19:37  2026-12-01 19:38
predict          ok           17469  2026-12-01 19:54  2026-12-01 19:56
```

A `failed` row shows the error under it. The full log of scheduled runs:
`journalctl --user -u mtg-oracle-daily`.

> The schedule only runs while your computer is on and you are logged in. A
> server will remove that limit later.

## Step 5: See today's spike candidates

```sh
backend/.venv/bin/mtg-oracle predict --top 10
```

This retrains the model on all collected history, checks how well it would
have done on recent weeks, and lists the cards most likely to spike. It takes
about a minute and a half. (The daily run already does this; run it by hand to
see the full report.)

The report has three parts.

**1. How much to trust it.** The model is tested on weeks it didn't train on:

```
Backtest: trained on 2026-09-02 to 2026-10-13, tested on 2026-10-28 to 2026-11-17
  Spikes among all cards:         0.5%
  Spikes among model's top 50:   10.2%  (19.5x random)
  Spikes among top 50 by 7-day momentum: 7.2%
```

Here, only 0.5% of cards spiked in those weeks, but 10.2% of the model's daily
top 50 did: about 20 times better than picking at random, and better than just buying
what rose last week. A *spike* means a price at least 30% higher, held from
day 8 to day 14 after the prediction.

**2. What it learned.** The signals that raise (+) or lower (−) spike odds
most, for example: cheaper cards spike more often, and so do cards that Card
Kingdom prices above TCGplayer.

**3. The candidates**, one printing per card, with the reasons behind each:

```
  5. Q, Your Illustrious Host (trc)  $2.49  27%
       - 1-day change +46%
       - 30-day volatility 19.1% a day
       - price $2.49
  7. Venser, Visionary Traveler (mbc)  $6.86  21%
       - not listed at Card Kingdom
       - not legal in Legacy
       - printing released 43 days ago
```

The percentage is the estimated chance of a spike in the next two weeks. Read
it as a ranking, not a promise. Check the reasons: a card that already jumped
a lot (a big 30-day change) may be late to buy.

Only printings at $2 or more, in the normal (non-foil) finish, are scored.

## Step 6: Follow releases and precons

```sh
backend/.venv/bin/mtg-oracle releases
```

**The release calendar** combines the sets Scryfall lists with products
announced earlier (Step 7):

```
Release calendar:
  2027-02-05 (in 66 days)  Nauctis: The Sunken Realm, 4 precons
      - Seal the Deal (RW, Gallorte)
      - Merfolk Regiment (GWU, Captain Hanno Corolean, Merfolk)
      - Blood in the Water (UR, Shredmouth)
      - Terrors of the Abyss (BGU, The Ignoble Serpent / Zekes)
  ...
  2027-08-06 (in 248 days)  Universes Beyond set (unnamed; speculated to be Star Wars) (speculated), 4 precons
```

**New commanders and themed precons**, and the existing cards that fit them,
by creature type, keyword or theme, within the commander's colors:

```
  Merfolk Regiment precon (Nauctis: The Sunken Realm) — cares about: type merfolk
    69 cards fit. Strongest fits, then most played on EDHREC:
      Thassa's Oracle (thb) $28.47, EDHREC #464 — tribal: merfolk
      Tatyova, Benthic Druid (cmm) $1.58, EDHREC #485 — tribal: merfolk
      Emry, Lurker of the Loch (eld) $7.36, EDHREC #600 — tribal: merfolk
```

These fits also feed the spike model, from the day a commander is spoiled until
30 days after release.

**Announced reprints:** cards about to be reprinted in a main product. A
reprint usually pushes the price down, above all when it's in a precon:

```
Announced reprints in main products (reprint risk), by cheapest current printing:
  Crucible of Worlds: reprinted in nac (2027-02-05), from $26.25 today — in a precon
```

The calendar lists upcoming releases first. Recently released commanders are
capped at 10; add `--all` to see every one.

## Step 7: Add newly announced products

When a product or precon is announced before Scryfall lists it, add it to
`backend/src/mtg_oracle/analysis/announced_releases.toml`:

```toml
[[release]]
name = "Nauctis: The Sunken Realm"
set_codes = ["nau", "nac"]          # Scryfall codes, once they exist
released_at = 2027-02-05
announced_at = 2026-12-01           # when you learned about it
confidence = "confirmed"            # or "speculated": calendar only
precon_count = 4

  [[release.precon]]
  name = "Merfolk Regiment"
  colors = "GWU"
  commanders = ["Captain Hanno Corolean"]
  tribes = ["Merfolk"]              # what the deck is about, if known
```

- `tribes`, `themes` and `keywords` let a precon score cards before its
  commanders are spoiled. Theme names come from the list at the top of
  `analysis/releases.py` (for example `tokens`, `lifegain`, `graveyard`).
- Once a listed commander appears on Scryfall, its real rules text replaces
  these hints automatically.
- Run `mtg-oracle releases` afterwards to check your entry.

## Step 8: Check the model against your own picks

List your purchases in `my-picks.toml` in the project folder. Start from the
example: `cp picks.example.toml my-picks.toml`. The file stays on your
computer; it is never committed to git.

```toml
[[pick]]
card = "Nicol Bolas, Dragon-God"   # English name, as on Scryfall
set_code = "war"
collector_number = "207"
finish = "normal"
language = "pt"
bought_at = 2026-10-01
quantity = 4
price_paid = 21.89                 # per copy
currency = "BRL"
observed_price = 79.99             # optional: today's price you checked
observed_at = 2026-12-01
observed_source = "LigaMagic, cheapest listing"
```

Then run:

```sh
backend/.venv/bin/mtg-oracle picks
```

```
Nicol Bolas, Dragon-God (WAR #207, normal, pt) x4, bought 2026-10-01 for BRL 21.89 each
  Your result: BRL 21.89 -> 79.99 (+265%) per LigaMagic, cheapest listing on 2026-12-01
  TCGplayer: $10.68 on buy date, peak $41.13 (2026-10-25), $23.32 on 2026-12-01
  You paid $4.20 at that day's dollar rate (R$ 5.2079): -61% vs. TCGplayer that day
  Brazilian premium today: R$ 79.99 vs. TCGplayer x dollar rate R$ 129.86 (-38%)
  Model replay on 2026-10-01 (trained only on 2026-09-02 to 2026-09-17):
    spike probability 2%, rank 230 of 17,170 printings (top 1.3%)
      - not listed at Card Kingdom
      - 1-day change +13%
      - 30-day volatility 6.0% a day
      - fits Tam, the Possibility (pfra) [planeswalkers]
    What happened: spiked by the model's definition (+213% on days 8 to 14 after)
```

The **model replay** answers "would MTG Oracle have flagged this on the day I
bought it?". It retrains using only what was known before that day, so the
answer is fair. Here it ranked the card in the top 1.3% of 17,170 printings and
saw why: it fits Tam, the Possibility, a new commander that cares about
planeswalkers.

Picks bought before our price history starts (2026-09-02), and foil picks, are
listed with the reason they can't be replayed yet. Add picks that didn't rise
too: they show where the model would have kept you out.

## Step 9: Explore the data yourself (optional)

Open the database:

```sh
docker compose exec db psql -U oracle -d oracle
```

Paste the queries below at the `oracle=#` prompt. Type `\q` to leave.

**Price a card in USD and BRL.** The cheapest printings of Sol Ring today,
converted with the latest PTAX rate. Replace `'Sol Ring'` with any card name:

```sql
SELECT c.set_code, p.source, p.price AS usd,
       round(p.price * fx.sell, 2) AS brl
FROM prices p
JOIN cards c ON c.id = p.card_id
CROSS JOIN LATERAL (
  SELECT sell FROM fx_rates
  WHERE base = 'USD' AND quote = 'BRL' AND day <= p.day
  ORDER BY day DESC LIMIT 1
) fx
WHERE c.name = 'Sol Ring'
  AND p.currency = 'USD' AND p.finish = 'normal'
  AND p.price_type <> 'buylist'
  AND p.day = (SELECT max(day) FROM prices)
ORDER BY usd
LIMIT 5;
```

```
 set_code |  source  | usd  | brl
----------+----------+------+------
 tdc      | manapool | 1.11 | 6.18
 soc      | manapool | 1.14 | 6.35
```

This is USD converted at the official rate. It doesn't include the Brazilian
market premium.

**Find cards stores want.** When a store's buylist (what it pays you) is close
to its retail price, the store expects the card to sell fast:

```sql
SELECT c.name, c.set_code, r.price AS retail, b.price AS buylist,
       round(100 * b.price / r.price) AS buylist_pct
FROM prices r
JOIN prices b ON b.card_id = r.card_id AND b.day = r.day
             AND b.finish = r.finish
             AND b.source = 'cardkingdom' AND b.price_type = 'buylist'
JOIN cards c ON c.id = r.card_id
WHERE r.source = 'cardkingdom' AND r.price_type = 'retail'
  AND r.finish = 'normal' AND r.price >= 5
  AND r.day = (SELECT max(day) FROM prices)
ORDER BY buylist_pct DESC
LIMIT 10;
```

```
        name         | set_code | retail | buylist | buylist_pct
---------------------+----------+--------+---------+-------------
 Fierce Guardianship | cmm      | 109.99 |   75.00 |          68
 Mana Vault          | uma      | 139.99 |   95.00 |          68
```

## Quick reference

| I want to... | Command |
| --- | --- |
| See spike candidates | `mtg-oracle predict --top 25` |
| See releases, precons, fitting cards and reprints | `mtg-oracle releases` (`--all` for every recent commander) |
| Replay my purchases against the model | `mtg-oracle picks` (reads `my-picks.toml`) |
| Get today's data | `mtg-oracle collect daily` |
| Collect every day automatically | `deploy/install-timer.sh` (from the project folder) |
| Check the latest runs | `mtg-oracle status` |
| Stop the daily runs | `systemctl --user disable --now mtg-oracle-daily.timer` |
| Load past prices (~90 days) | `mtg-oracle backfill prices` |
| Load past USD/BRL rates | `mtg-oracle backfill fx --since 2020-01-01` |
| Update the database after an upgrade | `mtg-oracle migrate` |

## Words used in this guide

- **Printing:** one version of a card in one set. Sol Ring has hundreds.
- **Spike:** a price at least 30% higher, held from 8 to 14 days later.
- **Backtest:** testing the model on past weeks it didn't learn from.
- **Retail / buylist:** what a store charges you / pays you for a card.
- **PTAX:** Banco Central do Brasil's official daily dollar rate.
- **Precon:** a preconstructed deck, such as a Commander deck.
- **Reprint risk:** a card about to be printed again, which usually lowers its
  price.

## Coming soon

- Foil cards in spike predictions (and foil picks in `mtg-oracle picks`)
- Commander popularity (EDHREC) and metagame trends; bans as dated events
- Biggest movers and price charts
- A web dashboard with watchlists and spike alerts by email and Discord
