# MTG Oracle

A decision-making tool for the Magic: The Gathering singles market. It collects
daily card prices (TCGplayer, Card Kingdom, Manapool, Cardmarket) and the
USD/BRL rate, tracks new releases, spoiled commanders and announced precons, and
estimates which cards are likely to spike, with the reasons for each.

## Questions it answers

- Which cards are likely to spike in the next two weeks, and why?
- Which existing cards fit the commanders and precons coming out?
- Which announced reprints put a card's price at risk?
- How well did the model do on past weeks, and on your own purchases?

Planned: Commander popularity and metagame trends, bans, a web dashboard and
alerts by email and Discord.

## Documentation

- [User guide](docs/user-guide.md): step-by-step tutorial.
- [Technical documentation](docs/technical.md): architecture, diagrams, data
  model, spike model, changelog and roadmap.

## Running locally

Requires Docker and Python 3.12+.

```sh
docker compose up -d --wait          # TimescaleDB on localhost:5432
cd backend
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/mtg-oracle migrate         # create or update the schema
.venv/bin/mtg-oracle collect daily   # collect today's data and score spike candidates
.venv/bin/mtg-oracle backfill prices # once: ~90 days of price history
.venv/bin/pytest
```

Settings come from environment variables; see `.env.example`.

### Commands

| Command | What it does |
| --- | --- |
| `collect daily` | Every step below, in order, then `predict` |
| `collect sets` | Scryfall sets, including upcoming sets and precons |
| `collect cards` | Scryfall paper cards (rules text, keywords, spoiler dates) and their market price |
| `collect ids` | MTGJSON to Scryfall id mapping (needed before `collect prices`) |
| `collect prices` | MTGJSON retail and buylist prices for today |
| `collect fx` | PTAX USD/BRL rate for the last 30 days |
| `collect prune` | Delete large raw files older than `RAW_KEEP_DAYS` |
| `predict [--top N]` | Train and backtest the spike model, score today's cards, show reasons |
| `releases [--all]` | Release calendar, new commanders and precons with fitting cards, reprint risk |
| `picks` | Replay your purchases (`my-picks.toml`) against the model, point in time |
| `status` | Latest run of each step |
| `backfill prices` | MTGJSON's ~90 days of price history (large download) |
| `backfill fx --since 2020-01-01` | PTAX history |

`deploy/install-timer.sh` schedules `collect daily` every day with a systemd
user timer.
