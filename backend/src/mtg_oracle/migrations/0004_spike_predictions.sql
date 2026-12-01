-- Each training run of the spike model, with its settings and backtest results.
CREATE TABLE model_runs (
    id          bigserial PRIMARY KEY,
    trained_at  timestamptz NOT NULL DEFAULT now(),
    model       text NOT NULL,
    params      jsonb NOT NULL,
    metrics     jsonb NOT NULL,
    latest_day  date NOT NULL
);

-- Spike probability per printing for a day, with the reasons behind it.
CREATE TABLE spike_predictions (
    day          date NOT NULL,
    card_id      uuid NOT NULL,
    model_run_id bigint NOT NULL REFERENCES model_runs (id) ON DELETE CASCADE,
    probability  real NOT NULL,
    price        numeric(12, 2) NOT NULL,
    reasons      jsonb NOT NULL,
    PRIMARY KEY (day, card_id)
);
CREATE INDEX spike_predictions_day_prob_idx ON spike_predictions (day, probability DESC);
