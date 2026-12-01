CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Sets from Scryfall. A released_at in the future marks an upcoming set or precon.
CREATE TABLE sets (
    code            text PRIMARY KEY,
    name            text NOT NULL,
    set_type        text NOT NULL,
    released_at     date,
    card_count      integer NOT NULL DEFAULT 0,
    parent_set_code text,
    digital         boolean NOT NULL DEFAULT false,
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sets_released_at_idx ON sets (released_at);

-- One row per paper printing (Scryfall id).
CREATE TABLE cards (
    id               uuid PRIMARY KEY,
    oracle_id        uuid,
    name             text NOT NULL,
    set_code         text NOT NULL,
    collector_number text NOT NULL,
    rarity           text NOT NULL,
    type_line        text,
    mana_cost        text,
    cmc              numeric,
    colors           text[],
    color_identity   text[] NOT NULL DEFAULT '{}',
    legalities       jsonb NOT NULL DEFAULT '{}',
    edhrec_rank      integer,
    reserved         boolean NOT NULL DEFAULT false,
    released_at      date,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX cards_oracle_id_idx ON cards (oracle_id);
CREATE INDEX cards_name_idx ON cards (lower(name));
CREATE INDEX cards_set_code_idx ON cards (set_code);

-- MTGJSON keys its prices by its own uuid; this maps them to Scryfall ids.
CREATE TABLE card_identifiers (
    mtgjson_uuid uuid PRIMARY KEY,
    scryfall_id  uuid NOT NULL
);
CREATE INDEX card_identifiers_scryfall_id_idx ON card_identifiers (scryfall_id);

-- Daily prices per printing.
--   source:     scryfall, tcgplayer, cardkingdom, cardmarket, ligamagic, ...
--   price_type: market (Scryfall), retail, buylist
--   finish:     normal, foil, etched
CREATE TABLE prices (
    day        date NOT NULL,
    card_id    uuid NOT NULL,
    source     text NOT NULL,
    price_type text NOT NULL,
    finish     text NOT NULL,
    currency   text NOT NULL,
    price      numeric(12, 2) NOT NULL,
    PRIMARY KEY (card_id, source, price_type, finish, currency, day)
);
SELECT create_hypertable('prices', by_range('day', INTERVAL '1 month'));

-- Daily exchange rates. PTAX has no rate on weekends and holidays:
-- use the latest rate on or before the day you need.
CREATE TABLE fx_rates (
    day    date NOT NULL,
    base   text NOT NULL,
    quote  text NOT NULL,
    source text NOT NULL,
    buy    numeric(12, 6) NOT NULL,
    sell   numeric(12, 6) NOT NULL,
    PRIMARY KEY (base, quote, source, day)
);
