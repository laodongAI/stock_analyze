CREATE TABLE IF NOT EXISTS audit.migration_exceptions (
    exception_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id UUID NOT NULL REFERENCES audit.migration_batches(batch_id),
    source_database TEXT NOT NULL,
    source_table TEXT NOT NULL,
    source_pk TEXT,
    exception_type TEXT NOT NULL,
    message TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);