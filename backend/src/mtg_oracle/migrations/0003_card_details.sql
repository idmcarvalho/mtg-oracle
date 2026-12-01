-- Card details used by spike analysis: rules text and keywords (synergy with new
-- commanders), and when a card became public (to avoid looking into the future).
ALTER TABLE cards
    ADD COLUMN oracle_text   text,
    ADD COLUMN keywords      text[] NOT NULL DEFAULT '{}',
    ADD COLUMN previewed_at  date,
    -- Set on insert only: the day MTG Oracle first saw this printing.
    ADD COLUMN first_seen_at timestamptz NOT NULL DEFAULT now();

-- When a printing became public: its preview date if Scryfall has one; otherwise
-- the day we first saw it, or two weeks before release for cards older than our
-- collection (spoiler season usually starts about two weeks before release).
CREATE VIEW card_known_at AS
SELECT id AS card_id,
       COALESCE(
           previewed_at,
           LEAST(first_seen_at::date, released_at - 14),
           first_seen_at::date
       ) AS known_at
FROM cards;
