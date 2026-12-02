-- The quality of the day before, sent by the laptop after midnight (skoolathome quality): the
-- parent's page « Qualité ». One report per day; sent again, it replaces the first one.
CREATE TABLE quality_reports (
    day         date PRIMARY KEY,
    body        jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
