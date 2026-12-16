CREATE TABLE IF NOT EXISTS audit.migration_checkpoints (
    batch_id UUID NOT NULL REFERENCES audit.migration_batches(batch_id),
    source_database TEXT NOT NULL,
    source_table TEXT NOT NULL,
    last_source_pk TEXT,
    rows_processed BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (batch_id, source_database, source_table)
);