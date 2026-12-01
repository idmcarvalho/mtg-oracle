# MTG Oracle

A decision-making tool for the Magic: The Gathering singles market. It watches
prices in the international market (USD) and the Brazilian market (BRL, LigaMagic),
tracks what is being played in the main formats (Commander, Pauper, Modern, and
others), and uses upcoming releases and precons to flag cards likely to spike.

## Questions it should answer

- Which cards are likely to spike soon, and why (meta shift, new commander,
  precon synergy, ban/unban, supply drying up)?
- Where is a card cheaper: USD converted to BRL, or LigaMagic? Is the gap worth
  importing or selling?
- Which upcoming sets or precons put a card at risk of reprint (price drop)?
- How did past spikes look, and how did our predictions do?

## Documentation

- [User guide](docs/user-guide.md): step-by-step tutorial.
- [Technical documentation](docs/technical.md): architecture, diagrams, data model, sources.

## Running locally

Requires Docker and Python 3.12+.

```sh
docker compose up -d --wait          # TimescaleDB on localhost:5432
cd backend
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/mtg-oracle migrate         # create or update the schema
.venv/bin/mtg-oracle collect daily   # sets, cards, MTGJSON ids + prices, USD/BRL rate
.venv/bin/pytest
```

Settings come from environment variables; see `.env.example`.

### Collectors

| Command | What it loads |
| --- | --- |
| `collect sets` | Scryfall sets, including upcoming sets and precons |
| `collect cards` | Scryfall paper cards and their daily TCGplayer/Cardmarket market price |
| `collect ids` | MTGJSON to Scryfall id mapping (needed before `collect prices`) |
| `collect prices` | MTGJSON retail and buylist prices for today |
| `collect fx` | PTAX USD/BRL rate for the last 30 days |
| `backfill prices` | MTGJSON's ~90 days of price history (large download) |
| `backfill fx --since 2020-01-01` | PTAX history |

Raw downloads are kept, compressed, under `data/raw/<source>/<day>/` (relative to
where the command runs, or `RAW_DATA_DIR`) so they can be reprocessed. Run `collect daily` once a day (cron or a systemd timer).
