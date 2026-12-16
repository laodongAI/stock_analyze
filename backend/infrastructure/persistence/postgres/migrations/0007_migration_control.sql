CREATE TABLE IF NOT EXISTS audit.migration_batches (
    batch_id UUID PRIMARY KEY,
    source_database TEXT NOT NULL,
    source_fingerprint CHAR(64),
    status TEXT NOT NULL CHECK (status IN ('running','completed','failed','rolled_back')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    rows_total BIGINT NOT NULL DEFAULT 0,
    rows_migrated BIGINT NOT NULL DEFAULT 0,
    rows_skipped BIGINT NOT NULL DEFAULT 0,
    rows_failed BIGINT NOT NULL DEFAULT 0
);