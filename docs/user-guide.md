# MTG Oracle: user guide

Last updated: 2026-12-01

This tutorial walks you through MTG Oracle step by step. By the end you will
have today's market data on your computer and will have answered three
questions:

1. Which precons and sets are coming?
2. How much does a card cost in USD, converted to BRL?
3. Which cards do stores buy back at the highest share of their retail price?

> **Today MTG Oracle is a data collector.** You use it from the terminal and ask
> questions in SQL. The web dashboard, spike alerts, email and Discord are
> coming. This guide grows as they arrive.

## Before you start

You need [Docker](https://docs.docker.com/get-docker/) and Python 3.12 or newer.

## Step 1: Start the database

From the project folder:

```sh
docker compose up -d --wait
```

This starts the database in the background. You only need to do this once per
computer restart.

## Step 2: Install MTG Oracle

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/mtg-oracle migrate
```

`migrate` prepares the database. Run it again after each update to MTG Oracle.
It is safe to repeat.

## Step 3: Collect today's data

```sh
.venv/bin/mtg-oracle collect daily
```

In about a minute this downloads:

- every paper card and set, including announced precons
- today's prices from TCGplayer, Card Kingdom, Manapool and Cardmarket
- the official USD/BRL rate from Banco Central do Brasil

Run it once a day. Prices are kept day by day, so the history needed to spot
spikes builds up over time.

**Optional:** load the last ~90 days of prices right away (a large download):

```sh
.venv/bin/mtg-oracle backfill prices
```

## Step 4: Open the database

```sh
docker compose exec db psql -U oracle -d oracle
```

You are now at a `oracle=#` prompt. Paste the queries below. Type `\q` to leave.

## Step 5: See what's coming

Upcoming sets and Commander precons are where reprints and new synergies come
from:

```sql
SELECT code, name, set_type, released_at
FROM sets
WHERE released_at > current_date
  AND set_type IN ('expansion', 'commander', 'masters', 'draft_innovation')
ORDER BY released_at;
```

```
 code |                name                 | set_type  | released_at
------+-------------------------------------+-----------+-------------
 nac  | Nauctis: The Sunken Realm Commander | commander | 2027-02-05
 nau  | Nauctis: The Sunken Realm           | expansion | 2027-02-05
```

## Step 6: Price a card in USD and BRL

The cheapest printings of Sol Ring today, converted with the latest PTAX rate.
Replace `'Sol Ring'` with any card name:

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

Once LigaMagic prices are added, you will be able to compare this with what the
same card costs in Brazil.

## Step 7: Find cards stores want

When a store's buylist (what it pays you) is close to its retail price, the
store expects the card to sell fast. That often comes before a price rise:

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
| Get today's data | `mtg-oracle collect daily` |
| Refresh only sets | `mtg-oracle collect sets` |
| Refresh only the USD/BRL rate | `mtg-oracle collect fx` |
| Load past prices (~90 days) | `mtg-oracle backfill prices` |
| Load past USD/BRL rates | `mtg-oracle backfill fx --since 2020-01-01` |
| Update the database after an upgrade | `mtg-oracle migrate` |

## Words used in this guide

- **Printing:** one version of a card in one set. Sol Ring has hundreds.
- **Retail:** what a store charges you.
- **Buylist:** what a store pays you for a card.
- **PTAX:** Banco Central do Brasil's official daily dollar rate.
- **Precon:** a preconstructed deck, such as a Commander deck.

## Coming soon

- Brazilian prices from LigaMagic
- News events (bans, reprint announcements) from MTGStocks
- Commander and metagame trends
- A web dashboard with watchlists and spike alerts by email and Discord
