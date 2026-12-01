-- One row per step of each collection run, so failed or missed days are visible.
CREATE TABLE collector_runs (
    id          bigserial PRIMARY KEY,
    run_id      uuid NOT NULL,
    step        text NOT NULL,
    status      text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'ok', 'failed')),
    row_count   integer,
    error       text,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX collector_runs_step_started_idx ON collector_runs (step, started_at DESC);
