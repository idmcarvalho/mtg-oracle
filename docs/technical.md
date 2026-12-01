# MTG Oracle: technical documentation

Last updated: 2026-12-01

How MTG Oracle is built, how its data flows and how to extend it. For using it,
see the [user guide](user-guide.md).

## 1. Status

| Component | Status |
| --- | --- |
| Database (TimescaleDB) and migrations | Done |
| Collectors: Scryfall, MTGJSON, PTAX | Done, run by `mtg-oracle collect daily` |
| Collectors: LigaMagic, EDHREC, metagames, MTGStocks News | Planned (LigaMagic and MTGStocks need permission first, see §3) |
| Daily scheduling | Not set up yet |
| Spike scoring | Planned |
| API, accounts, alerts (dashboard, email, Discord) | Planned |
| Web dashboard | Planned |

Current version: 0.1.0. Past and planned versions are in §13 Evolution.

## 2. System overview

```mermaid
flowchart LR
    subgraph Sources
        SF[Scryfall<br/>cards, sets, prices]
        MJ[MTGJSON<br/>retail + buylist prices]
        BCB[Banco Central<br/>PTAX USD/BRL]
        LM[LigaMagic<br/>BRL prices]:::planned
        NEWS[MTGStocks News<br/>announcements]:::planned
        META[EDHREC, MTGO,<br/>MTGTop8]:::planned
    end

    subgraph Backend [Python backend]
        COL[Collectors]
        RAW[(Raw snapshots<br/>data/raw)]
        DB[(PostgreSQL +<br/>TimescaleDB)]
        SCORE[Spike scoring]:::planned
        API[FastAPI]:::planned
        NOTIFY[Notifier]:::planned
    end

    SF & MJ & BCB & LM & NEWS & META --> COL
    COL --> RAW
    COL --> DB
    DB --> SCORE --> DB
    DB --> API --> WEB[React dashboard]:::planned
    SCORE --> NOTIFY --> EMAIL[Email]:::planned & DISCORD[Discord]:::planned

    classDef planned stroke-dasharray: 5 5
```

Dashed boxes are planned. The database is the contract between components:
collectors write to it, scoring and the API read from it, and none of them call
each other directly.

## 3. Golden sources

The sources whose data we trust and build predictions on.

| Source | Data | Access | Status |
| --- | --- | --- | --- |
| [Scryfall](https://scryfall.com/docs/api) | Card catalog, sets and release dates (upcoming precons), daily TCGplayer and Cardmarket market prices | Free API + daily bulk file (gzipped JSON Lines) | Active |
| [MTGJSON](https://mtgjson.com) | Retail and buylist prices: TCGplayer, Card Kingdom, Manapool, Cardmarket. `AllPrices` keeps ~90 days | Free daily files (`.json.xz`) | Active |
| [Banco Central do Brasil, PTAX](https://dadosabertos.bcb.gov.br) | Official daily USD/BRL rate | Free OData API | Active |
| [MTGStocks News](https://www.mtgstocks.com/news) | Reprint announcements, spoilers, bans, market commentary: events that start or end spikes | Every path (site, API, `robots.txt`) returns an AWS WAF bot challenge to automated clients | **Blocked**: needs written permission or API access from MTGStocks. We do not get around bot protection |
| LigaMagic | Brazilian market prices (BRL), stock | No public API | **Blocked**: check terms of use, or ask for a partnership |
| EDHREC | Commander inclusion rates | Unofficial JSON endpoints | Planned |
| MTGO decklists, MTGTop8, MTGGoldfish | Pauper/Modern/Legacy metagame share | Official decklists + scraping | Planned |

## 4. Data flow

### Daily run

`mtg-oracle collect daily` runs these steps in order (about 70 seconds,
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
    CLI->>DB: upsert paper cards + Scryfall prices
    CLI->>MJ: AllIdentifiers.json.xz
    CLI->>DB: upsert MTGJSON uuid → Scryfall id
    CLI->>MJ: AllPricesToday.json.xz
    CLI->>DB: upsert retail + buylist prices
    CLI->>BCB: rates for the last 30 days
    CLI->>DB: upsert fx_rates
```

Every step is idempotent: rerunning on the same day reuses the downloaded
files and overwrites the same rows. The 30-day PTAX window fills gaps left by
missed runs.

### Inside a collector

```mermaid
flowchart LR
    A[Download] --> B[Raw snapshot<br/>data/raw/source/day/]
    B --> C[Stream parse<br/>ijson / JSON Lines]
    C --> D[Pure row functions<br/>card_row, price_rows...]
    D --> E[db.upsert<br/>COPY to temp table,<br/>INSERT ... ON CONFLICT]
```

- Large files are streamed, never loaded whole.
- Row functions are pure (dict in, tuples out), so tests need no network or
  database.
- `db.upsert` batches 100,000 rows at a time.

## 5. Data model

```mermaid
erDiagram
    sets ||--o{ cards : "set_code"
    cards ||--o{ prices : "card_id"
    cards ||--o{ card_identifiers : "scryfall_id"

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
        text collector_number
        text rarity
        text type_line
        numeric cmc
        text_list color_identity
        jsonb legalities "per format"
        int edhrec_rank
        bool reserved
        date released_at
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
```

Conventions:

- **One row per printing.** Use `oracle_id` to group all printings of a card.
- **`prices`** is a TimescaleDB hypertable with monthly chunks.
  - `source`: `scryfall`, `tcgplayer`, `cardkingdom`, `manapool`, `cardmarket`
    (later `ligamagic`)
  - `price_type`: `market` (Scryfall), `retail`, `buylist`
  - `finish`: `normal`, `foil`, `etched`
- **No foreign keys** from `prices`, so collectors can load in any order. Join
  on `card_id` when reading.
- **`fx_rates`** has no weekend or holiday rows. Use the latest rate on or
  before the day you need (see the user guide for the query).
- Only paper cards are stored. MTGO and Arena prices are skipped.

## 6. Code layout

```
mtg-oracle/
├── CLAUDE.md                 Rules for working on this repo (keep docs current)
├── docker-compose.yml        Local TimescaleDB
├── .env.example              Settings
├── docs/
│   ├── technical.md          This file
│   └── user-guide.md         Tutorial for users
└── backend/
    ├── pyproject.toml        Package, dependencies, `mtg-oracle` command
    ├── src/mtg_oracle/
    │   ├── cli.py            Commands: migrate, collect, backfill
    │   ├── config.py         Settings from environment variables
    │   ├── db.py             connect, migrate (SQL files), upsert
    │   ├── http.py           HTTP client, streamed downloads
    │   ├── migrations/       Numbered SQL files, applied once each
    │   └── collectors/
    │       ├── scryfall.py   Sets, cards, Scryfall prices
    │       ├── mtgjson.py    Id mapping, retail/buylist prices
    │       └── ptax.py       USD/BRL rate
    └── tests/                Parser tests (no network, no database)
```

## 7. Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql://oracle:oracle@localhost:5432/oracle` | Database connection |
| `RAW_DATA_DIR` | `data/raw` (relative to where the command runs) | Raw snapshot folder |
| `USER_AGENT` | `MTGOracle/0.1` | Sent to every source (Scryfall requires one) |

## 8. Extending

### Adding a source

1. Add `collectors/<source>.py` with pure row functions and a `collect_*`
   function that downloads, saves the raw snapshot and calls `db.upsert`.
2. If it needs new tables, add the next numbered file in `migrations/`. Never
   edit a migration that has already been applied.
3. Add parser tests in `tests/` with small hand-written payloads.
4. Add the step to `cli.py` (and to `daily` if it runs every day).
5. Update this document (§1, §3, §4, §5, §6) and the user guide.

Check a source's terms and `robots.txt` before writing a collector. If a source
blocks automated clients, ask for permission instead of getting around it.

### Changing the schema

```sh
# add backend/src/mtg_oracle/migrations/0002_<name>.sql, then:
.venv/bin/mtg-oracle migrate
```

## 9. Operations

- **Scheduling:** run `mtg-oracle collect daily` once a day, after ~11:00 UTC
  (Scryfall's bulk file updates around 10:00 UTC). Not set up yet.
- **Backfill:** `backfill prices` loads MTGJSON's ~90 days once.
  `backfill fx --since YYYY-MM-DD` loads PTAX history.
- **Storage:** raw snapshots grow ~190 MB/day (~70 GB/year). A retention rule
  is still to be decided, for example keeping price files and only the latest
  id mapping.
- **Tests:** `cd backend && .venv/bin/pytest`

## 10. Planned design

### Spike scoring

Start with transparent rules, so each alert explains itself. Move to a trained
model (for example gradient boosting) once enough spikes are labelled.

Signals: price momentum, USD vs. BRL gap, buylist/retail ratio, falling stock,
EDHREC inclusion trend, metagame share trend, reprint risk from upcoming sets,
synergy with spoiled commanders and precons, news events (bans, reprints).

### Users and alerts

Several users, each with an account, watchlists and alert rules (for example:
spike score above X, price up Y% in a week, USD/BRL gap above Z%).

- **Auth:** email and password (argon2), plus "Log in with Discord".
- **Roles:** admin (sources, global Discord channels) and user.

```mermaid
flowchart LR
    S[Scoring] -->|alert| Q[(alerts table)]
    Q --> N[Notifier worker]
    N --> D[Dashboard<br/>notifications table]
    N --> E[Email<br/>Resend / Postmark / SES]
    N --> W[Discord<br/>channel webhook]
    N --> L[(delivery log:<br/>retries, no duplicates)]
```

## 11. Technical decisions

| Decision | Why |
| --- | --- |
| Python for collectors, scoring and API | Best scraping and data/ML libraries. The bottlenecks are rate-limited sources and the database, not CPU |
| Go: keep as an option for the API and notifier | Good fit if they become busy services. The database contract keeps that rewrite contained |
| Rust: not used | No gain here worth the slower iteration |
| TimescaleDB | Price history is a time series; plain PostgreSQL for everything else |
| Keep raw snapshots | Sources keep little history (MTGJSON ~90 days); raw files let us reprocess |
| Plain SQL migrations | Small and readable; revisit Alembic when the API adds an ORM |

## 12. Risks and open questions

- **LigaMagic and MTGStocks access:** both block or lack automated access.
  Without permission we have no BRL prices and no news feed.
- **Which formats first?** We suggest Commander, since it drives most spikes.
- **Raw data retention** (see §9).

## 13. Evolution

The full record of how MTG Oracle changes: what shipped, and what comes next.
When a roadmap item ships, move it to the changelog with what was actually
done.

```mermaid
flowchart LR
    V1[0.1 Foundation<br/>done]:::done --> V2[0.2 Reliable<br/>collection]
    V2 --> V3[0.3 Market and<br/>demand sources]
    V3 --> V4[0.4 Spike<br/>scoring v1]
    V4 --> V5[0.5 API and<br/>accounts]
    V5 --> V6[0.6 Alerts]
    V5 --> V7[0.7 Dashboard]
    V6 & V7 --> V8[0.8 Production<br/>deployment]
    V8 --> V10[1.0 Learned<br/>predictions]

    classDef done fill:#2e7d32,color:#fff
```

### Changelog

#### 0.1.0 Foundation (2026-12-01, initial commit)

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
  with indexes on release date, oracle id, lowercase name and set code (see §5).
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
  not used. Reasons in §11.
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

#### 0.2 Reliable collection

Make daily collection run by itself and show when it fails.

- Schedule `collect daily` (systemd timer or cron) after ~11:00 UTC.
- Run `backfill prices` once to load MTGJSON's ~90 days.
- `collector_runs` table: start, end, rows and errors per step, so missed or
  failed days are visible.
- Exit with an error code when any step fails, and retry failed downloads.
- Raw data retention: keep price files, keep only the latest id mapping, and
  compress or move older snapshots.
- Continuous integration: run tests on every push.

#### 0.3 Market and demand sources

Add the Brazilian market and the signals that drive demand.

- **LigaMagic (BRL prices and stock).** *Blocked:* needs terms-of-use review or
  a partnership. Includes mapping LigaMagic listings to Scryfall printings.
- **EDHREC:** commander popularity and card inclusion rates over time.
- **Metagames:** archetype share for Pauper and Modern from official MTGO
  decklists, then MTGTop8 and MTGGoldfish.
- **Bans and unbans:** Wizards announcements as dated events.
- **MTGStocks News:** announcements, reprints and spoilers as dated events.
  *Blocked:* needs permission (see §3).
- `events` table for dated market events (ban, reprint announced, set release,
  precon reveal) shared by all news sources.

#### 0.4 Spike scoring v1

Rules that score each card daily and explain why.

- Define a spike (for example: price up 50% within 14 days and holding) and
  label past spikes from collected history.
- Signals: price momentum, USD vs. BRL gap, buylist/retail ratio, falling
  stock, EDHREC trend, metagame trend, reprint risk from upcoming sets,
  synergy with spoiled commanders and precons, events.
- `scores` table with the score and the reasons behind it.
- Backtesting: how past scores matched real spikes.
- Arbitrage view: cards cheaper in USD (converted) than on LigaMagic, and the
  reverse.

#### 0.5 API and accounts

- FastAPI service reading the database.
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

- Card page: price history in USD and BRL by store.
- Spike list with the reasons for each score.
- Arbitrage opportunities.
- Release calendar with reprint risk.
- Watchlists, alert rules and notifications.

#### 0.8 Production deployment

- Docker Compose on a VPS with HTTPS.
- Database backups and restore tests.
- Monitoring and alerts for failed collections.

#### 1.0 Learned predictions

- Train a model (for example gradient boosting) on labelled spikes.
- Compare it with the rules from 0.4 before replacing them.
- Track prediction accuracy over time on the dashboard.
