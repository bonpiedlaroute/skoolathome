-- The night judge's reading of each sheet (skoolathome quality): kept so that a sheet read once
-- is not read again, and sent to Langfuse as scores on the sheet's trace.
CREATE TABLE agent.night_reviews (
    sheet_id            text PRIMARY KEY REFERENCES agent.sheets (id) ON DELETE CASCADE,
    day                 date NOT NULL,
    judge_model         text NOT NULL,
    sheet_updated_at    timestamptz NOT NULL,  -- the sheet read: made again, it is read again
    review              jsonb NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    sent_to_langfuse_at timestamptz
);
CREATE INDEX night_reviews_day_idx ON agent.night_reviews (day);
