# MTG Oracle: technical documentation

Last updated: 2026-12-01

How MTG Oracle is built, how its data flows and how to extend it. For using it,
see the [user guide](user-guide.md).

## 1. Status

| Component | Status |
| --- | --- |
| Database (TimescaleDB) and migrations | Done |
| Collectors: Scryfall, MTGJSON, PTAX | Done, run by `mtg-oracle collect daily` |
| Daily scheduling, run log, retries, raw retention | Done (systemd user timer, `collector_runs`, `mtg-oracle status`) |
| Continuous integration | Done (GitHub Actions: unit + database tests) |
| Price history | 90-day MTGJSON backfill loaded (2026-09-02 onward); grows daily |
| **Spike analysis** (model, backtest, release and precon signals) | Done: `mtg-oracle predict`, `mtg-oracle releases` (§5) |
| Announced releases and precons | Done: hand-edited file, read by the analysis (§5.4) |
| Your picks, replayed against the model | Done: `mtg-oracle picks` and `my-picks.toml` (§5.6) |
| Collectors: EDHREC, metagames, bans | Planned (0.4) |
| Market analytics views (movers, charts) | Planned (0.4) |
| API, accounts, alerts (dashboard, email, Discord) | Planned |
| Web dashboard | Planned |
| MTGStocks, LigaMagic | Parked (§3) |

Current version: 0.3.0. Past and planned versions are in §14 Evolution.

## 2. System overview

```mermaid
flowchart LR
    subgraph Sources
        SF[Scryfall<br/>cards, sets, spoilers, prices]
        MJ[MTGJSON<br/>retail + buylist prices]
        BCB[Banco Central<br/>PTAX USD/BRL]
        ANN[Announced releases<br/>hand-edited file]
        META[EDHREC, MTGO,<br/>bans]:::planned
    end

    subgraph Backend [Python backend]
        COL[Collectors]
        RAW[(Raw snapshots<br/>data/raw)]
        DB[(PostgreSQL +<br/>TimescaleDB)]
        SPIKE[Spike analysis<br/>features, model, backtest]
        API[FastAPI]:::planned
        NOTIFY[Notifier]:::planned
    end

    SF & MJ & BCB & META --> COL
    COL --> RAW
    COL --> DB
    DB --> SPIKE
    ANN --> SPIKE
    SPIKE -->|predictions, model runs| DB
    DB --> API --> WEB[React dashboard]:::planned
    SPIKE --> NOTIFY --> EMAIL[Email]:::planned & DISCORD[Discord]:::planned

    classDef planned stroke-dasharray: 5 5
```

Dashed boxes are planned. The database is the contract between components:
collectors write to it, analysis and the API read from it, and none of them call
each other directly.

## 3. Sources

| Source | Data | Access | Status |
| --- | --- | --- | --- |
| [Scryfall](https://scryfall.com/docs/api) | Card catalog with rules text, keywords and spoiler dates; sets and release dates (upcoming precons); daily TCGplayer and Cardmarket market prices | Free API + daily bulk file (gzipped JSON Lines) | Active |
| [MTGJSON](https://mtgjson.com) | Retail and buylist prices: TCGplayer, Card Kingdom, Manapool, Cardmarket. `AllPrices` keeps ~90 days | Free daily files (`.json.xz`) | Active |
| [Banco Central do Brasil, PTAX](https://dadosabertos.bcb.gov.br) | Official daily USD/BRL rate | Free OData API | Active |
| Announced releases file | Products and precons announced before Scryfall lists them: dates, colors, commanders, themes | `analysis/announced_releases.toml`, edited by hand | Active |
| EDHREC | Commander inclusion rates | Unofficial JSON endpoints | Planned |
| MTGO decklists, MTGTop8, MTGGoldfish | Pauper/Modern/Legacy metagame share | Official decklists + scraping (after checking terms) | Planned |
| [MTGStocks](https://www.mtgstocks.com/news) | News, price statistics | Every path returns an AWS WAF bot challenge to automated clients | **Parked** (2026-12-01): needs access from MTGStocks |
| LigaMagic | Brazilian prices (BRL), stock | No public API. Behind Cloudflare; card pages load but prices are not in the page as text. `robots.txt` asks for one request every 6 minutes and disallows price history, user, collection and store pages (checked 2026-12-01) | **Parked** (2026-12-01): needs a partnership or API access |

**Access policy.** We collect only what a source allows automated clients to
read. When a source blocks them (bot challenges, CAPTCHAs, WAF rules, hidden
prices), we ask the owner for access and do not work around the block: no
browser automation posing as a person, CAPTCHA solvers, fingerprint spoofing,
proxy rotation or logging in with a personal account to scrape. This keeps the
project within the sources' terms and keeps IPs and accounts from being banned.

## 4. Data collection

### Daily run

`mtg-oracle collect daily` runs these steps in order (about 3 minutes in total,
~190 MB downloaded):

```mermaid
sequenceDiagram
    participant CLI as mtg-oracle
    participant SF as Scryfall
    participant MJ as MTGJSON
    participant BCB as PTAX
    participant DB as Database

    CLI->>SF: GET /sets
    CLI->>DB: upsert sets
    CLI->>SF: GET bulk-data/default-cards, then the .jsonl.gz file
    CLI->>DB: upsert paper cards (with rules text, keywords, preview date) + Scryfall prices
    CLI->>MJ: AllIdentifiers.json.xz
    CLI->>DB: upsert MTGJSON uuid → Scryfall id
    CLI->>MJ: AllPricesToday.json.xz
    CLI->>DB: upsert retail + buylist prices
    CLI->>BCB: rates for the last 30 days
    CLI->>DB: upsert fx_rates
    CLI->>CLI: prune large raw files older than RAW_KEEP_DAYS
    CLI->>DB: predict: train, backtest, save today's spike predictions
```

- **Run log:** each step is recorded in `collector_runs` (status, rows,
  error, start and end). `mtg-oracle status` shows the latest run of each step
  and when it last succeeded.
- **Failures:** a failed step is logged and rolled back, and the remaining
  steps still run. The command exits with code 1 if any step failed, so the
  systemd timer marks the run as failed.
- **Idempotent:** rerunning on the same day reuses the downloaded files and
  overwrites the same rows. The 30-day PTAX window fills gaps left by missed
  runs.

### Inside a collector

```mermaid
flowchart LR
    A[Download<br/>with retries] --> B[Raw snapshot<br/>data/raw/source/day/]
    B --> C[Stream parse<br/>ijson / JSON Lines]
    C --> D[Pure row functions<br/>card_row, price_rows...]
    D --> E[db.upsert<br/>COPY to temp table,<br/>INSERT ... ON CONFLICT]
```

- Requests and downloads retry network errors and HTTP 429/5xx up to 4
  attempts, waiting 2, 4 then 8 seconds (or the server's `Retry-After`, up to
  60 s). Other errors fail at once.
- Large files are streamed, never loaded whole.
- Row functions are pure (dict in, tuples out), so tests need no network or
  database.
- `db.upsert` batches 100,000 rows at a time.

## 5. Spike analysis

`mtg-oracle predict` estimates, for every printing, the probability of a price
spike in the next two weeks, and explains each estimate. It runs as the last
step of the daily collection.

```mermaid
flowchart LR
    P[(prices)] --> Q[Data quality<br/>filters]
    C[(cards, sets,<br/>card_known_at)] --> R
    A[announced_releases.toml] --> R[Release and precon<br/>signals]
    Q --> F[Price features<br/>+ spike labels]
    F & R --> D[Dataset<br/>day × printing]
    D --> B[Backtest<br/>time split]
    D --> M[Train on all<br/>labelled days]
    M --> S[Score latest day<br/>+ reasons]
    B & S --> O[(model_runs,<br/>spike_predictions)]
```

### 5.1 What counts as a spike

A printing spikes on day *t* when the median of its price over days *t+8* to
*t+14* is at least **30%** above its price on day *t*. Using a week's median
two weeks out means a one-day blip doesn't count; the rise has to last.
`SpikeDefinition` in `analysis/features.py` holds these numbers.

### 5.2 Which prices and cards

- **Reference price:** TCGplayer retail, normal finish (the most liquid USD
  market). Card Kingdom retail and buylist add the store's view of demand.
  Foils are not modelled yet.
- **Smoothing:** every series is replaced by its trailing 3-day median, so a
  single bad day can't fake a spike. Trailing, so it never uses future prices.
- **Scored cards:** printings at **$2 or more** that day. Under $2, prices move
  with a handful of listings and fees eat any gain.
- **Data quality filters:**
  - printings whose typical Card Kingdom / TCGplayer ratio is above 4× or below
    ¼× are dropped (one store has the wrong product mapped; 109 dropped on
    2026-12-01);
  - a Card Kingdom buylist above its retail price is treated as missing;
  - days where the price jumped more than 20% on more than 3 of the last 30
    days are skipped (too erratic to trust);
  - tokens, Un-set cards and basic lands are not scored.

### 5.3 Features

| Group | Feature | Meaning |
| --- | --- | --- |
| Price | `log_price` | Price level (log) |
| | `ret_1`, `ret_7`, `ret_30` | Change over 1, 7 and 30 days |
| | `vol_30` | Volatility of daily changes over 30 days |
| | `z_30` | Distance from the 30-day average, in standard deviations |
| Store demand | `buylist_ratio` | Card Kingdom buylist / retail |
| | `buylist_ratio_chg_7` | Its change over 7 days |
| | `ck_tcg_ratio` | Card Kingdom / TCGplayer price |
| | `ck_missing` | Not listed at Card Kingdom |
| Card | `log_edhrec_rank` | EDHREC popularity rank (log) |
| | `reserved` | On the Reserved List |
| | `legal_commander` … `legal_standard` | Legal in Commander, Modern, Pauper, Legacy, Standard |
| | `rarity_rank` | Common 0 to mythic 3 |
| Releases | `log_days_since_release` | Printing age (log days) |
| | `n_printings` | Printings of the card known that day |
| | `reprint_upcoming` | A reprint in a main product is announced and not yet released |
| | `reprint_in_precon` | …and it is in a Commander product |
| | `reprint_recent` | Reprinted in a main product in the last 30 days |
| Precon synergy | `synergy_tribal` | Active new commanders/precons that care about one of the card's creature types |
| | `synergy_keyword` | …about one of its keywords |
| | `synergy_theme` | …about a theme it contributes to (counters, tokens, lifegain…) |

### 5.4 Release and precon signals

**Synergy sources** are what can create new demand for existing cards:

1. **New commanders:** legendary creatures (or "can be your commander" cards)
   printed for the first time, outside tokens and Un-sets.
2. **Themed precons** from the announced releases file, until one of their
   commanders is spoiled. After that, the commander's real rules text speaks
   for the deck.

Each source has:

- a **profile**: what its rules text cares about.
  - *Creature types* it names, matched case-sensitively with plurals
    ("Merfolk you control"). The vocabulary only includes types found on at
    least 3 real creatures, minus everyday words ("time", "saga").
  - *Keywords* it mentions, ignoring lines that just list its own keywords
    ("Flying, haste").
  - *Themes* (`THEMES` in `analysis/releases.py`), each with two patterns: the
    commander has to *care* ("whenever you gain life"); the card has to
    *contribute* ("you gain 3 life"). A fetchland sacrificing itself is not a
    sacrifice card.
- a **color identity**: a card fits only if its color identity is inside the
  source's, and it is legal in Commander. Changelings fit every creature type.
- an **active window**: from the day the source became public until 30 days
  after release.

**No look-ahead.** A card's public date comes from the view `card_known_at`:
Scryfall's `previewed_at` when present; otherwise the day MTG Oracle first saw
the printing, or two weeks before release for printings older than our
collection. Training on day *t* only sees sources and reprints public by *t*.

**Announced releases file** (`backend/src/mtg_oracle/analysis/announced_releases.toml`):
products that Scryfall doesn't list yet, or lists only partly. Per release:
date, `announced_at`, `confidence` (`confirmed` or `speculated`), Scryfall set
codes and precons. Per precon: colors, commanders, and optionally tribes,
themes and keywords. Speculated releases only appear in the calendar. Unknown
theme names are rejected at load time. Current contents (provided by the user
on 2026-12-01): Nauctis (Feb 5, 2027), Marvel: Darkhold Destiny (Apr 9),
Kamigawa: Titanbreach (Jun 4), an unnamed Universes Beyond set (Aug 6,
speculated Star Wars), Zhalfir (Oct 1) and an unnamed Universes Beyond set
(Nov 19, speculated Warhammer 40,000).

### 5.5 Model and backtest

- **Model:** logistic regression on standardized features, with missing values
  replaced by the median (`analysis/model.py`). It was chosen because each
  prediction splits into per-feature contributions (coefficient × standardized
  value). The top three positive contributions become the reasons shown to
  users.
- **Backtest:** train on early days, test on the last 21 labelled days. Training
  stops 14 days before the test starts, so no training label uses test-period
  prices:

```mermaid
gantt
    dateFormat YYYY-MM-DD
    axisFormat %b %d
    section Backtest (2026-12-01 run)
    Train                         :done, 2026-09-02, 2026-10-13
    Gap: no label leakage         :crit, 2026-10-13, 2026-10-28
    Test                          :active, 2026-10-28, 2026-11-18
    No label yet (future unknown) :2026-11-18, 2026-12-02
```

- **Metrics:** spike rate, precision in the top 50 per day (compared with
  ranking by 7-day momentum), ROC AUC and average precision. Every run stores
  them, its settings and all learned weights in `model_runs`.
- **Final model:** refit on every labelled day, then score the latest day into
  `spike_predictions`.

**Results on 2026-12-01** (19,819 printings, 91 days, 401 synergy sources):

| Metric | Value |
| --- | --- |
| Spikes among all scored cards (test period) | 0.5% |
| Spikes among the model's top 50 per day | **10.2% (19.5× random)** |
| Spikes among the top 50 by 7-day momentum | 7.2% |
| ROC AUC / average precision | 0.723 / 0.027 |

Strongest learned signals: lower price (−0.70), Card Kingdom priced above
TCGplayer (+0.35), lower EDHREC popularity (+0.26), strong Card Kingdom buylist
(+0.26), not listed at Card Kingdom (+0.23), newer printing (−0.22 for age).
Release signals are weak so far: `reprint_in_precon` −0.05, `synergy_tribal`
+0.02, `synergy_keyword` +0.02, `synergy_theme` +0.01. With only two Commander
releases in 90 days of history (Reality Fracture and Star Trek), there are too
few precon events to learn from. These weights should grow more reliable as
history accumulates.

### 5.6 Your picks

`mtg-oracle picks` reads `my-picks.toml` (personal, excluded from git; format
in `picks.example.toml`) and, for each purchase, shows:

- the result you observed (for example the cheapest LigaMagic listing today);
- the TCGplayer price on the buy date, its peak since and today;
- what you paid in USD at that day's PTAX rate, compared with TCGplayer that
  day, and today's Brazilian premium or discount;
- a **point-in-time replay**: the model trained only on labels fully known
  before the buy date (cutoff = buy date − 14 days), scored on the buy date,
  with its rank among all printings, reasons (including synergy sources active
  that day), and whether the card then spiked by the model's definition.

Picks outside our price history or in a foil finish are listed, with the reason
they can't be replayed.

**First case: Nicol Bolas, Dragon-God (WAR #207), bought 2026-10-01.**

| | |
| --- | --- |
| Paid | R$ 21.89 each = $4.20 at PTAX 5.2079, **61% below** TCGplayer's $10.68 that day |
| After | TCGplayer peak $41.13 (2026-10-25), $23.32 on 2026-12-01; LigaMagic R$ 79.99 (+265%) |
| Cause | Reality Fracture's planeswalker theme: Tam, the Possibility, Ajani Unrelenting, Kiora of Salt and Sand and the `frc` precon, spoiled Sep 10–18 |
| Replay | Trained on Sep 2–17 only: rank 230 of 17,170 printings (top 1.3%), synergy "fits Tam, the Possibility [planeswalkers]" detected; then +213% (a spike) |

Lessons from it, now in the code or the roadmap:

- The "planeswalkers" theme was missing (every theme ignored planeswalker
  text, because most cards mention planeswalkers only as removal targets). It
  was added, with a guard against "creature or planeswalker you control".
- The Brazilian market lagged the US spike by weeks. Spotting that lag needs
  BRL prices (parked with LigaMagic).

### 5.7 Limitations

- **90 days of history**, so one backtest split; results will move as data
  grows.
- **Point-in-time gaps:** EDHREC rank and format legality are today's values,
  not the values on each past day.
- **Normal finish only;** foils (e.g. Buster Sword foil) are not scored yet.
- **USD only.** No Brazilian prices while LigaMagic is parked.
- **Already-spiked cards** can still rank high, because the model reads
  continuing momentum as a signal.

## 6. Data model

```mermaid
erDiagram
    sets ||--o{ cards : "set_code"
    cards ||--o{ prices : "card_id"
    cards ||--o{ card_identifiers : "scryfall_id"
    cards ||--o{ spike_predictions : "card_id"
    model_runs ||--o{ spike_predictions : "model_run_id"

    sets {
        text code PK
        text name
        text set_type "expansion, commander, masters..."
        date released_at "future = upcoming"
        int card_count
        text parent_set_code
        bool digital
    }
    cards {
        uuid id PK "Scryfall printing id"
        uuid oracle_id "same for all printings"
        text name
        text set_code
        text rarity
        text type_line
        text oracle_text "rules text"
        text_list keywords
        text_list color_identity
        jsonb legalities "per format"
        int edhrec_rank
        bool reserved
        date released_at
        date previewed_at "spoiler date"
        timestamptz first_seen_at "set on insert"
    }
    card_identifiers {
        uuid mtgjson_uuid PK
        uuid scryfall_id
    }
    prices {
        date day PK
        uuid card_id PK
        text source PK
        text price_type PK
        text finish PK
        text currency PK
        numeric price
    }
    fx_rates {
        date day PK
        text base PK
        text quote PK
        text source PK
        numeric buy
        numeric sell
    }
    collector_runs {
        bigint id PK
        uuid run_id "one per command"
        text step "sets, cards, ids, prices, fx, prune, predict, backfill-*"
        text status "running, ok, failed"
        int row_count
        text error
        timestamptz started_at
        timestamptz finished_at
    }
    model_runs {
        bigint id PK
        timestamptz trained_at
        text model
        jsonb params "settings"
        jsonb metrics "backtest, weights"
        date latest_day
    }
    spike_predictions {
        date day PK
        uuid card_id PK
        bigint model_run_id FK
        real probability
        numeric price
        jsonb reasons "feature, contribution, text"
    }
```

Conventions:

- **One row per printing.** Use `oracle_id` to group all printings of a card.
- **`prices`** is a TimescaleDB hypertable with monthly chunks (12 GB for the
  90-day backfill).
  - `source`: `scryfall`, `tcgplayer`, `cardkingdom`, `manapool`, `cardmarket`
  - `price_type`: `market` (Scryfall), `retail`, `buylist`
  - `finish`: `normal`, `foil`, `etched`
- **No foreign keys** from `prices`, so collectors can load in any order. Join
  on `card_id` when reading.
- **`card_known_at`** (view): the day each printing became public (§5.4).
- **`fx_rates`** has no weekend or holiday rows. Use the latest rate on or
  before the day you need.
- Only paper cards are stored. MTGO and Arena prices are skipped.

## 7. Code layout

```
mtg-oracle/
├── CLAUDE.md                 Rules for working on this repo (keep docs current)
├── docker-compose.yml        Local TimescaleDB
├── .env.example              Settings
├── picks.example.toml        Format of my-picks.toml (your purchases, not committed)
├── .github/workflows/ci.yml  Tests on every push (Python 3.12 and 3.14)
├── deploy/
│   ├── install-timer.sh      Installs the daily systemd user timer
│   └── systemd/              Service and timer units (@REPO@ is filled in)
├── docs/
│   ├── technical.md          This file
│   └── user-guide.md         Tutorial for users
└── backend/
    ├── pyproject.toml        Package, dependencies, `mtg-oracle` command
    ├── src/mtg_oracle/
    │   ├── cli.py            Commands: migrate, collect, backfill, status, predict, releases
    │   ├── config.py         Settings from environment variables
    │   ├── db.py             connect, migrate (SQL files), upsert
    │   ├── http.py           HTTP client, retries, streamed downloads
    │   ├── runs.py           Run log (collector_runs)
    │   ├── retention.py      Raw snapshot pruning
    │   ├── migrations/       Numbered SQL files, applied once each
    │   ├── collectors/
    │   │   ├── scryfall.py   Sets, cards, Scryfall prices
    │   │   ├── mtgjson.py    Id mapping, retail/buylist prices
    │   │   └── ptax.py       USD/BRL rate
    │   └── analysis/
    │       ├── data.py       Loads cards and prices (COPY into pandas)
    │       ├── features.py   Smoothing, price features, spike labels
    │       ├── releases.py   Commanders, precons, synergy, reprints, announced file loader
    │       ├── model.py      Dataset, backtest, training, reasons, saving
    │       ├── report.py     Terminal reports (predictions, releases)
    │       ├── picks.py      Your purchases: ledger loader and point-in-time replay
    │       └── announced_releases.toml   Hand-edited release and precon list
    └── tests/
        ├── test_parsers.py   Source payload parsing
        ├── test_http.py      Retries (fake transport, no network)
        ├── test_retention.py Pruning rules
        ├── test_features.py  Labels, smoothing, quality filters, reasons
        ├── test_releases.py  Profiles, matching, precons, reprints
        ├── test_picks.py     Picks file and replay guards
        └── test_db.py        Migrations, upsert, run log (needs TEST_DATABASE_URL)
```

## 8. Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql://oracle:oracle@localhost:5432/oracle` | Database connection |
| `RAW_DATA_DIR` | `data/raw` (relative to where the command runs) | Raw snapshot folder |
| `RAW_KEEP_DAYS` | `14` | Days to keep large raw catalog files (see §10) |
| `USER_AGENT` | `MTGOracle/0.1` | Sent to every source (Scryfall requires one) |
| `TEST_DATABASE_URL` | unset | Tests only: server where database tests create temporary databases |

Analysis settings live in code: `Settings` in `analysis/model.py` (minimum
price $2, jump and store-mismatch filters, 21 test days, top 50) and
`SpikeDefinition` in `analysis/features.py` (14-day horizon, 7-day window,
+30%).

## 9. Extending

### Adding a source

1. Add `collectors/<source>.py` with pure row functions and a `collect_*`
   function that downloads, saves the raw snapshot and calls `db.upsert`.
2. If it needs new tables, add the next numbered file in `migrations/`. Never
   edit a migration that has already been applied.
3. Add parser tests in `tests/` with small hand-written payloads.
4. Add the step to `cli.py` (and to `DAILY_STEPS` if it runs every day).
5. Update this document and the user guide.

Check a source's terms and `robots.txt` first, and follow the access policy
(§3).

### Adding an announced product

Edit `analysis/announced_releases.toml` (format in the file header) and run
`mtg-oracle releases` to check that it loads and shows up as expected.

### Adding a theme or model feature

- **Theme:** add a `(cares, contributes)` pattern pair to `THEMES` in
  `analysis/releases.py`, with a test in `tests/test_releases.py`.
- **Feature:** compute it as a day × printing frame in `build_dataset`, add it
  to `FEATURES` (and a wording in `describe` if needed), then compare the
  backtest before and after.

### Changing the schema

```sh
# add backend/src/mtg_oracle/migrations/000N_<name>.sql, then:
.venv/bin/mtg-oracle migrate
```

## 10. Operations

- **Scheduling:** `deploy/install-timer.sh` installs a systemd user timer that
  runs `collect daily` (including `predict`) at 11:30 UTC (Scryfall's bulk
  file updates around 10:00 UTC). It starts the database first and catches up
  after the computer was off. User timers run only while you are logged in,
  unless lingering is on (`loginctl enable-linger $USER`). Installed on the
  development machine on 2026-12-01.
  - Logs: `journalctl --user -u mtg-oracle-daily`
  - Next run: `systemctl --user list-timers mtg-oracle-daily.timer`
  - Remove: `systemctl --user disable --now mtg-oracle-daily.timer`
- **Monitoring:** `mtg-oracle status` lists the latest run of each step, its
  rows, errors and the last success.
- **Backfill:** `backfill prices` loads MTGJSON's ~90 days (done 2026-12-01:
  62.0 million rows in 28.5 minutes). `backfill fx --since YYYY-MM-DD` loads
  PTAX history.
- **Storage:** the `prune` step deletes large catalog files (Scryfall cards
  ~80 MB, MTGJSON ids ~115 MB, `AllPrices`) older than `RAW_KEEP_DAYS`. Daily
  price files (~4.5 MB) and sets are kept forever, about 1.7 GB/year. The
  `prices` table is 12 GB for 90 days (~50 GB/year). Compressing old chunks is
  an open item (§14 roadmap).
- **Prediction run time:** about 95 seconds (loading 26,000 printings × 91 days
  via `COPY`, features, two model fits).
- **Tests:** `cd backend && .venv/bin/pytest`. Database tests run only with
  `TEST_DATABASE_URL` set, for example
  `TEST_DATABASE_URL=postgresql://oracle:oracle@localhost:5432/oracle`. They
  create and drop their own temporary databases and never touch existing data.
- **CI:** GitHub Actions runs every test on Python 3.12 and 3.14, with a
  TimescaleDB service, on each push and pull request.

## 11. Planned design

### Market analytics

Views over our own prices: biggest movers over 1, 7 and 30 days per store,
card statistics (high, low, moving averages, volatility), buylist strength,
price charts with releases and bans marked. Built as SQL views or TimescaleDB
continuous aggregates; shown by the CLI first, then the API and dashboard.

### Users and alerts

Several users, each with an account, watchlists and alert rules (for example:
spike probability above X, price up Y% in a week).

- **Auth:** email and password (argon2), plus "Log in with Discord".
- **Roles:** admin (sources, global Discord channels) and user.

```mermaid
flowchart LR
    S[Spike analysis] -->|alert| Q[(alerts table)]
    Q --> N[Notifier worker]
    N --> D[Dashboard<br/>notifications table]
    N --> E[Email<br/>Resend / Postmark / SES]
    N --> W[Discord<br/>channel webhook]
    N --> L[(delivery log:<br/>retries, no duplicates)]
```

## 12. Technical decisions

| Decision | Why |
| --- | --- |
| Python for collectors, analysis and API | Best scraping and data/ML libraries. The bottlenecks are rate-limited sources and the database, not CPU |
| Go: kept as an option for the API and notifier | Good fit if they become busy services. The database contract keeps that rewrite contained |
| Rust: not used | No gain here worth the slower iteration |
| TimescaleDB | Price history is a time series; plain PostgreSQL for everything else |
| Keep raw snapshots | Sources keep little history (MTGJSON ~90 days); raw files let us reprocess |
| Plain SQL migrations | Small and readable; revisit Alembic when the API adds an ORM |
| Never work around bot protection | Stays within sources' terms; avoids bans of IPs and accounts (§3) |
| Run log in the database | Same place as the data; `status` and, later, the dashboard read it directly |
| systemd user timer for scheduling | Already on the machine, catches up missed runs, logs to the journal. Moves to the server in 0.8 |
| Logistic regression for spikes | Explainable per card, robust with little history; a stronger model waits until it can be compared on more data (1.0) |
| Backtest with a 14-day gap | Labels look 14 days ahead; without the gap, training labels would see test-period prices |
| Announced releases as a file in the repo | Few entries, edited by a person, reviewed in git; no admin UI needed yet |

## 13. Risks and open questions

- **Little history:** 90 days and two Commander releases. Precon signals can't
  be trusted until more releases are collected; keep the daily run going.
- **Scheduling on a laptop:** the timer runs only while the computer is on and
  you are logged in. A missed day's MTGJSON prices can be recovered with
  `backfill prices` within 90 days; its Scryfall prices are lost. Moving to a
  server (0.8) fixes this.
- **Storage growth** of `prices` (~50 GB/year) until compression is decided.
- **Brazilian prices:** with LigaMagic parked, BRL is only USD × PTAX, which
  misses both the Brazilian premium (Buster Sword foil: R$ 549.90 on LigaMagic
  vs. R$ 327 from TCGplayer) and the Brazilian lag (Nicol Bolas: bought 61%
  below the US price; still 38% below on 2026-12-01). Both come from the
  user's checks on 2026-12-01.
- **Which formats first?** We suggest Commander, since it drives most spikes.

## 14. Evolution

The full record of how MTG Oracle changes: what shipped, and what comes next.
When a roadmap item ships, move it to the changelog with what was actually
done.

```mermaid
flowchart LR
    V1[0.1 Foundation]:::done --> V2[0.2 Reliable<br/>collection]:::done
    V2 --> V3[0.3 Spike<br/>analysis]:::done
    V3 --> V4[0.4 Demand sources<br/>and analytics]
    V4 --> V5[0.5 API and<br/>accounts]
    V5 --> V6[0.6 Alerts]
    V5 --> V7[0.7 Dashboard]
    V6 & V7 --> V8[0.8 Production<br/>deployment]
    V8 --> V10[1.0 Stronger<br/>predictions]

    classDef done fill:#2e7d32,color:#fff
```

Green milestones are done.

### Changelog

#### 0.3.0 Spike analysis (2026-12-01)

A statistical tool that estimates spike probability for every printing, using
prices plus new releases, spoiled commanders, announced precons and reprints.

**Added**

- **Migration `0003_card_details`:** `cards.oracle_text`, `keywords`,
  `previewed_at` and `first_seen_at` (set on insert only), and the view
  `card_known_at` (the day each printing became public).
- **Migration `0004_spike_predictions`:** tables `model_runs` (settings,
  backtest metrics, learned weights) and `spike_predictions` (probability,
  price, reasons per printing and day).
- **Scryfall collector:** now stores rules text (double-faced cards joined with
  `//`), keywords and preview date.
- **`analysis` package** (§5): `data.py`, `features.py`, `releases.py`,
  `model.py`, `report.py`.
- **Announced releases file** with the 2027 schedule provided by the user:
  Nauctis (four precons with colors and commanders, Merfolk Regiment as
  Merfolk), Marvel: Darkhold Destiny (three named precons), Kamigawa:
  Titanbreach, Zhalfir, and two unnamed Universes Beyond sets marked
  speculated.
- **`mtg-oracle predict [--top N]`:** builds the dataset, backtests, trains,
  scores the latest day, saves, and prints the backtest, the strongest learned
  signals and the top candidates with reasons. Added to `collect daily` as the
  `predict` step.
- **Picks ledger and `mtg-oracle picks`** (§5.6): `my-picks.toml` (excluded
  from git), `picks.example.toml`, `analysis/picks.py`, point-in-time replay
  of each purchase. Seeded with the user's Nicol Bolas, Dragon-God and Buster
  Sword (foil) purchases.
- **"planeswalkers" theme**, found by replaying the Nicol Bolas pick; planeswalker
  cards count as contributing to it.
- **`backfill fx --since 2025-01-01`** run (480 days of PTAX), so purchases
  can be converted at their day's rate.
- **`mtg-oracle releases [--all]`:** release calendar (Scryfall + announced
  file), new commanders and themed precons with the cards that fit them best,
  and announced reprints in main products.
- **Dependencies:** `numpy`, `pandas`, `scikit-learn`.
- **Tests:** `test_features.py` (8), `test_releases.py` (13) and
  `test_picks.py` (2); 42 tests in total.

**Tuned during development** (each change checked against the backtest)

- Matching: case-sensitive creature types; type and keyword vocabularies need
  3+ cards; separate "cares" and "contributes" theme patterns; Un-set
  commanders and artifact subtypes (Equipment, Food, Treasure, Saga) excluded.
- Data quality: store-mismatch filter (4×), buylist above retail ignored,
  erratic series skipped (3+ jumps over 20% in 30 days), trailing 3-day
  smoothing, minimum price raised from $1 to $2, tokens and basic lands not
  scored. Together these took the top-50 hit rate from 14.7× to 20× random and
  removed obvious data errors (30th Anniversary listings at $1, a buylist at
  624% of retail) from the top of the list.
- Reprint risk counts only main products and values each card at its cheapest
  printing; basic lands are left out.
- Reasons for yes/no features say "not legal in Legacy" when the 0 value is
  what raised the odds; missing values (filled with the typical value) are
  never shown as reasons.

**Verified**

- Backtest on 2026-12-01: 10.2% of the model's daily top 50 spiked vs. 0.5%
  overall and 7.2% for momentum (details in §5.5).

#### 0.2.0 Reliable collection (2026-12-01)

Daily collection that runs by itself, retries, records every step and keeps
storage in check.

**Added**

- **Retries** (`http.with_retries`, `http.fetch`): network errors and HTTP
  429/5xx, 4 attempts, exponential backoff or `Retry-After`. All collectors use
  it.
- **Run log:** migration `0002_collector_runs`, `runs.run_step` (records
  status, rows, error; a failed step rolls back and the rest continue) and
  `mtg-oracle status`. Commands exit with code 1 when a step fails.
- **Raw retention:** `prune` step and `RAW_KEEP_DAYS` (default 14), keeping
  daily price files and sets forever.
- **Scheduling:** `deploy/systemd/` units and `deploy/install-timer.sh` (11:30
  UTC, catch-up after downtime). Installed and enabled on the development
  machine; first run 2026-12-02.
- **CI:** `.github/workflows/ci.yml`, Python 3.12 and 3.14 with a TimescaleDB
  service.
- **Database integration tests** (`test_db.py`), each in its own temporary
  database.

**Done**

- `backfill prices`: 61,969,847 rows for 2026-09-02 to 2026-12-01 in 28.5
  minutes; 54 MTGJSON cards had no Scryfall match. The `prices` table is 12 GB.

**Investigated**

- **LigaMagic:** card pages load behind Cloudflare, but prices are not in the
  page as text. `robots.txt` asks for one request every 6 minutes and
  disallows price history, user, collection and store pages. Automated access
  with a personal account was considered and rejected (terms, account ban,
  storing a password).

**Decided**

- Access policy: never work around bot protection (§3).
- MTGStocks and LigaMagic parked by the user on 2026-12-01; work continues
  with the sources we have.

**Not done**

- Compression of old `prices` chunks was proposed and put on hold.

#### 0.1.0 Foundation (2026-12-01, commit `7550c86`)

The data foundation: a database, the first three golden sources collected
daily, and the project documentation.

**Added**

- **Project setup:** git repository, `README.md`, `.gitignore` (ignores `.env`,
  `data/`, `.venv/`), `.env.example`, and `docker-compose.yml` running
  TimescaleDB `2.17.2-pg17` on `127.0.0.1:5432` with a persistent volume and a
  health check.
- **Python package `mtg-oracle`** (`backend/`), Python 3.12+, dependencies
  `httpx`, `ijson`, `psycopg[binary]`, and the `mtg-oracle` command.
- **Schema, migration `0001_market_data`:** tables `sets`, `cards`,
  `card_identifiers`, `prices` (hypertable, monthly chunks) and `fx_rates`,
  with indexes on release date, oracle id, lowercase name and set code (see §6).
- **`db.migrate`:** applies the numbered SQL files in `migrations/` once each,
  in order, and records them in `schema_migrations`.
- **`db.upsert`:** bulk loader. Copies 100,000-row batches into a temporary
  table with `COPY`, then `INSERT ... ON CONFLICT DO UPDATE`, so reruns
  overwrite rather than duplicate.
- **`http` module:** shared client (User-Agent, timeouts, redirects) and
  streamed downloads that keep a dated raw copy and skip files already
  downloaded that day.
- **Scryfall collector:**
  - `collect sets`: all sets, with release dates that reveal upcoming sets and
    precons.
  - `collect cards`: the `default-cards` bulk file. Keeps paper cards only and
    stores Scryfall's USD (TCGplayer) and EUR (Cardmarket) market prices for
    normal, foil and etched finishes, dated by the bulk file's `updated_at`.
- **MTGJSON collector:**
  - `collect ids`: maps MTGJSON uuids to Scryfall ids from `AllIdentifiers`.
  - `collect prices`: retail and buylist prices from `AllPricesToday` (paper
    only). Cards without a mapping are skipped and counted in a warning.
  - `backfill prices`: the same from `AllPrices` (~90 days).
- **PTAX collector:** `collect fx` loads the last 30 days of USD/BRL rates.
  `backfill fx --since` loads history in one-year chunks. When a day has several
  quotes, the last one is kept.
- **`collect daily`:** runs sets, cards, ids, prices and fx in that order.
- **Tests:** 6 parser tests (prices with missing values, double-faced cards,
  paper filter, MTGJSON flattening, id mapping, PTAX last quote per day). They
  need no network or database.
- **Documentation:** this document, the [user guide](user-guide.md) (a
  seven-step tutorial with queries checked against real data), and
  `CLAUDE.md`, which requires both docs to be updated with every code change.

**Fixed**

- The cards step crashed with `KeyError: 'download_uri'`. Scryfall now
  publishes the bulk file as gzipped JSON Lines under `jsonl_download_uri`. The
  collector reads that format and falls back to the older JSON array.

**Investigated**

- **MTGStocks News** was named a golden source. Every path (site, API,
  `robots.txt`, feeds) answers automated clients with an AWS WAF bot challenge,
  so no collector was built. It stays blocked until MTGStocks grants access.

**Decided**

- Python for the backend. Go kept as an option for the API and notifier. Rust
  not used. Reasons in §12.
- Several users with accounts. Alerts go to the dashboard, email and Discord.
- Collect data first: sources keep little history, so collectors come before
  scoring and the dashboard.

**Verified**

- The first full daily run loaded 1,070 sets, 111,109 paper cards, 125,706 id
  mappings, about 1.0 million price rows for 2026-12-01, and 20 days of USD/BRL
  rates, in about 70 seconds.

**Removed**

- `docs/architecture.md`, replaced by this document.

### Roadmap

Items are in order. *Blocked* means it waits on someone outside the project.

#### 0.4 Demand sources and analytics

- **Foils** in the spike model (Buster Sword foil and similar), so foil
  picks can be replayed.
- **More picks:** add past purchases, including ones that didn't rise, and
  report the model's hit rate on them.
- **EDHREC:** commander popularity and card inclusion rates over time (point-in-time
  EDHREC rank instead of today's).
- **Metagames:** archetype share for Pauper and Modern from official MTGO
  decklists, then MTGTop8 and MTGGoldfish (each after checking its terms).
- **Bans and unbans:** Wizards announcements as dated events in an `events`
  table.
- **Market analytics** views (§11) and a `mtg-oracle movers` command.
- **BRL estimate:** USD × PTAX × (1 + configurable Brazilian premium).
- **Storage:** decide on compressing old `prices` chunks.

#### 0.5 API and accounts

- FastAPI service reading the database, including predictions and reasons.
- Accounts: email and password (argon2) and "Log in with Discord". Roles: admin
  and user.
- Watchlists and alert rules per user.

#### 0.6 Alerts

- Notifier worker reading new alerts and delivering them to each user's
  channels.
- Dashboard notifications, email through a transactional provider, Discord
  channel webhooks.
- Delivery log with retries and no duplicate messages.

#### 0.7 Dashboard

React and TypeScript web app:

- Spike candidates with reasons; card page with price charts by store and
  releases marked on the timeline.
- Release calendar with precons, fitting cards and reprint risk.
- Watchlists, alert rules, notifications and collection health
  (`collector_runs`).

#### 0.8 Production deployment

- Docker Compose on a VPS with HTTPS; the daily timer moves there.
- Database backups and restore tests.
- Monitoring and alerts for failed collections.

#### 1.0 Stronger predictions

- With 6+ months of history and several Commander releases: gradient boosting
  or similar, compared with the logistic regression on the same backtest
  before replacing it.
- Train with the user's proven picks as extra labelled examples once enough
  of them fall inside our price history.
- Track prediction accuracy over time (stored predictions vs. what happened).

#### Parked

- **MTGStocks** (news, statistics) and **LigaMagic** (BRL prices): parked by
  the user on 2026-12-01. Revisit if either grants access.
