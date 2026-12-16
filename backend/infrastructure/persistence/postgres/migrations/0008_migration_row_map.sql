CREATE TABLE IF NOT EXISTS audit.migration_row_map (
    source_database TEXT NOT NULL,
    source_table TEXT NOT NULL,
    source_pk TEXT NOT NULL,
    target_schema TEXT NOT NULL,
    target_table TEXT NOT NULL,
    target_pk TEXT NOT NULL,
    source_checksum CHAR(64) NOT NULL,
    migration_version INTEGER NOT NULL,
    batch_id UUID NOT NULL REFERENCES audit.migration_batches(batch_id),
    migrated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_database, source_table, source_pk),
    UNIQUE (target_schema, target_table, target_pk)
);