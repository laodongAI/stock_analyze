# ADR-0001: PostgreSQL as the unified primary data store

- Status: Accepted direction; implementation is gated by source-database inventory and parity evidence.
- Decision date: 2026-12-16
- Scope: V1 operational/market data, V2 strategy assets and runs, paper trading ledgers, backtests, external broker evidence, and audit history.

## Context

The application currently persists related business capabilities across separate SQLite databases. The split has created duplicated connection factories, transaction policies, repository implementations, migration paths, and cross-store reconciliation work. The product requires a single authoritative persistence layer while preserving every V1/V2 capability and historical relationship.

The current repository inventory is static source inspection only. It does not establish the exact live schema, row counts, duplicate business keys, or runtime query distribution of the user's database files. No production migration or destructive cleanup may be based on this ADR alone.

## Decision

1. PostgreSQL is the single primary system of record after a verified cutover.
2. Redis is a disposable cache and coordination layer only. It is never authoritative for strategy versions, orders, fills, balances, frozen funds, FIFO lots, backtest results, or audit evidence.
3. SQLite V1 and V2 files remain immutable migration inputs and read-only archives after cutover. They are not deleted or silently rewritten.
4. PostgreSQL schemas are organized by business capability, not by the historical V1/V2 database boundary:
   - market: instruments, market sessions, daily/minute bars, source and synchronization provenance.
   - bonds: convertible-bond profiles, lifecycle events, terms, announcements, and stock mappings.
   - strategy: definitions, immutable versions, validation evidence, suites, suite versions, approvals, and snapshots.
   - trading: paper accounts, orders, fills, ledger events, positions/lots, reservations/frozen funds, broker evidence, and reconciliation.
   - backtest: jobs, runs, decision evidence, reports, review metrics, and research outputs.
   - audit: migration ledger, operational audit events, lineage and reconciliation exceptions.
5. A stable canonical identity is introduced only after source-key semantics are understood. Source provenance is retained for every migrated entity, including source database, source table, source primary key, migration batch, and source-row checksum.
6. Monetary values, fees, quantities and cost basis use exact decimal representations (PostgreSQL NUMERIC) where the business contract requires decimal arithmetic. Existing rounding, fee, slippage and cost-allocation semantics must be captured by golden tests before changing representations.
7. The PostgreSQL transaction boundary is expressed through the existing Application UnitOfWork port and a PostgreSQL adapter. A transaction is scoped to one PostgreSQL database transaction; no distributed-transaction guarantee is implied.
8. DuckDB may be evaluated as an isolated analytical execution engine only if representative benchmarks show a material benefit. It is not a second transactional source of truth.
9. MongoDB is not selected for core records. Existing optional archive behavior must be inventoried and either retained as a non-authoritative export/archive or replaced with PostgreSQL JSONB/event records based on retention and query requirements.
10. TimescaleDB, table partitioning and other specialized storage extensions are deferred until measured row volume, ingest rate, retention policy, and query plans justify them.

## Required migration controls

### A. Source baseline

For each SQLite source, capture a safe online backup and record:
- schema objects, columns, primary keys, indexes, foreign keys, triggers and views;
- per-table row counts and database integrity;
- business-key duplicates and orphan references;
- monetary/quantity aggregates and domain invariants;
- strategy-version, suite, snapshot, run, order, fill, FIFO-lot and broker-evidence lineage;
- representative query patterns, timings and EXPLAIN QUERY PLAN output.

The existing infrastructure.persistence.sqlite.schema_audit tool captures schema metadata, indexes, foreign keys, optional row counts, SQLite metadata, and safe backups. It does not yet detect domain duplicates, orphan relationships, ledger invariants, or query hotspots; those checks must be added after the actual schemas are available.

### B. Mapping and target design

For every source table, maintain an explicit mapping record containing:
- source database/table/key and target schema/table/key;
- transformation and normalization rules;
- null/default behavior and timestamp/time-zone semantics;
- conflict and duplicate policy;
- parent/child load order and foreign-key mapping;
- validation queries and acceptable tolerance (zero by default for ledger and identity data).

Do not merge tables merely because their names match. Preserve source namespaces and all historical references. Use deterministic source-to-target identity mappings and unique constraints to make batch retries idempotent.

### C. Backfill and reconciliation

1. Create a consistent read-only SQLite backup.
2. Backfill into an isolated PostgreSQL migration target using versioned, restartable batches.
3. Record each migrated source row in a migration ledger with a deterministic checksum.
4. Compare source and target counts, key sets, checksums, aggregates, and domain invariants.
5. Run V1/V2 golden regression cases against both the old SQLite snapshots and PostgreSQL.
6. Shadow-read from PostgreSQL while SQLite remains authoritative; record and investigate every mismatch.
7. Move writes to one authoritative writer at cutover. Do not implement uncontrolled dual writes to two independent databases.
8. Keep the original SQLite files unchanged and available for rollback/read-only historical inspection.

### D. Cutover gates

Cutover is prohibited until all of the following are true:
- every source table is classified as migrate, archive-only, derived/rebuildable, or obsolete with evidence;
- all required rows and references are accounted for;
- ledger balances, frozen funds, fees, partial fills, FIFO cost basis and realized P&L reconcile exactly under the existing rounding rules;
- strategy versions, suite snapshots, approvals, backtest runs and review evidence preserve their lineage;
- V1/V2 functional parity and API contract tests pass;
- restart, concurrency, rollback, idempotency and multi-worker tests pass against PostgreSQL;
- representative market-data and chart queries meet agreed latency and memory budgets;
- a tested rollback procedure exists.

## Implementation sequence

1. Inventory every branch, open PR, and commit not present in main; reconcile useful work without blindly merging divergent branches.
2. Finish source SQLite schema/data/index/lineage baseline using local safe copies.
3. Publish table-by-table mapping and PostgreSQL DDL/migration versions from that evidence.
4. Implement PostgreSQL connection pool, health checks, Repository adapters and UnitOfWork behind existing Application ports.
5. Migrate read-heavy market and reference data, then strategy/version history, then backtest/research records, then trading ledgers and broker evidence with stricter reconciliation.
6. Add shadow reads and golden parity checks.
7. Cut over to PostgreSQL as the only writer and primary reader.
8. Retire duplicate SQLite connection factories and legacy persistence adapters only after production-equivalent regression and rollback gates pass.
9. Optimize Redis cache keys, TTLs and invalidation; benchmark analytical acceleration separately.
10. Remove server, stock_analysis, strategy_v2 compatibility code only after import-graph, route, runtime and V1/V2 completeness gates pass.

## Explicit non-goals

- No immediate deletion of either SQLite database.
- No table-name-only merge or lossy ID remapping.
- No Redis-backed ledger or strategy-version persistence.
- No uncontrolled dual writes.
- No speculative adoption of MongoDB, DuckDB, or TimescaleDB for transactional data.
- No claim that the live database baseline, migration, or test suite has completed until supported by local reports and executable test results.

## Current blockers and evidence

The repository currently contains a read-only SQLite schema snapshot utility and a shared Application UnitOfWork Protocol with a SQLite implementation. The live SQLite files are not available through the GitHub repository connector. Therefore exact production schemas, duplicate keys, row counts, and ledger reconciliation cannot be established from repository source alone. The local safe-copy reports are a required input before generating production DDL or moving data.
