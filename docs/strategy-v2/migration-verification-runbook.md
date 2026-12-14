# Strategy V2 SQLite migration acceptance runbook

## Purpose

Validate schema initialization against a real database snapshot without migrating the live database in place. The verifier uses SQLite's online Backup API to create a consistent copy, then runs repository initializers against that copy.

## Windows / PowerShell

Run from the repository root after stopping no services only if a stable point-in-time backup is preferred. SQLite Backup API can capture a consistent committed snapshot while the application is running.

```powershell
cd E:\stock-analysis
python scripts\verify_strategy_v2_db_migrations.py `
  --database data_cache\strategy_v2.db `
  --output-dir data_cache\migration_acceptance `
  --workers 3
```

The command creates:
- a timestamped `*.migration-copy-*.db` database that receives the schema initializers;
- a timestamped JSON acceptance report containing source/copy integrity, foreign-key checks, original-table row counts, schema fingerprints, concurrent worker results and repeat-initialization stability.

## Acceptance rules

A report is accepted only when:
1. The source and backup copy pass `PRAGMA integrity_check`.
2. The source and migrated copy have no foreign-key violations.
3. All original tables still exist and their row counts are unchanged.
4. Concurrent initialization by independent processes completes without errors.
5. A second serial initialization leaves the schema fingerprint and row counts unchanged.

New tables, indexes, triggers and additive columns are expected migration outputs and are recorded in the report. The source DB is never passed to a repository constructor; all writes target the backup copy.

## Databases and safety boundaries

- `data_cache/strategy_v2.db`: use this verifier for Strategy V2 repository schema migrations.
- `data_cache/store.db`: V1 market data remains a read-only source for Strategy V2 adapters. Do not pass it to Strategy V2 repository initializers. V1 store migrations are separately covered by `tests/test_store_schema_migration.py`.
- Keep the generated migration copy and JSON report as acceptance evidence. Do not delete the pre-migration backup until the resulting schema and application-level parity checks have been reviewed.

## Important limitation

A successful migration-copy check proves schema initialization and row-count preservation for that captured database state. It does not prove V1/V2 trade parity, correct historical field semantics, or application-level recovery. Those require the dedicated M-03, M-07 and M-02 parity/review evidence.
