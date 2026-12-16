# Integration and migration status — 2026-12-16

## Branch and pull-request consolidation

- Active development target: `main`.
- Open pull requests: none. Draft PRs #20, #23, #24 and #25 were closed as superseded only after their relevant file changes were ported into `main` with focused commits. None was merged blindly.
- Source branches are retained for audit; no branch deletion was performed.
- Repository branch inventory at this snapshot: 23 branches including `main`.

### Reconciled refactor work

| Source work | Main integration |
|---|---|
| PR #20 — paper worker runtime | V1 `FusionPaperEngine` is a compatibility composition around Application `FusionPaperRuntime`; worker lifecycle is no longer owned by the legacy module. |
| PR #23 — market quote composition | Bond-detail query Application service, market service composition factories, and V1 quote/K-line compatibility delegation are in `main`. |
| PR #24 — Strategy Lab optimization and entry decision | Optimization domain primitives, Application optimization service, legacy registry gateway, and paper entry decision Application service are in `main`. The old V1 helper names delegate to the plural `domains.strategy.optimization` package; the source branch's singular import path was not copied. |
| PR #25 — paper ledger/worker/manual matching | Fusion and manual ledger repositories, worker/manual matching/degradation/execution services, legacy gateways/facades, route delegation, route inventory, broker fill-lineage reconciliation and associated tests are in `main`. The worker uses the Application entry-decision service. |

### Historical branches

The older `archive/*`, `feat/*`, `feature/*` and `fix/*` branches are retained. Their source paths frequently refer to the retired repository-root `server/` and `stock_analysis/` trees. Spot checks found canonical equivalents under `backend/api`, `backend/stock_analysis`, `backend/domains`, or the current Vue views. Branches with no commits ahead of `main` have no unique work to merge. Divergent historical branches are not merged merely to make their commit graphs converge; their remaining differences require feature-level review before any deletion.

## Architecture work now present in main

### Application and trading

- Quote and bond-detail query composition is in Application services and the composition root.
- Paper worker scan, next-bar matching, exit monitoring and degradation monitoring are invoked through Application services.
- Manual paper local-Bar matching is orchestrated by Application; repository methods receive computed fill facts and perform atomic ledger updates.
- Fusion/manual paper legacy modules are now compatibility facades over Infrastructure repositories or Application services.
- Broker reconciliation now matches broker deals to immutable V2 fills only by a unique exact signature (account/order, symbol, side, timezone-aware timestamp, quantity, price and fee). Ambiguous or unmatched lineage is reported rather than guessed.
- Paper-entry risk evaluation has a Domain policy with an injectable clock; the repository retains a compatibility adapter.
- The old V1 fusion module now delegates to the Infrastructure ledger repository; manual matching and worker orchestration are Application services. Further extraction is still required because the fusion ledger repository retains several approval, FIFO and execution rules.

### PostgreSQL foundation

- ADR: `backend/architecture/ADR-0001-postgresql-primary-store.md`.
- Added DB-API-compatible PostgreSQL `UnitOfWork`.
- Added a lifecycle-managed `psycopg_pool` adapter with health checks and an optional `postgres` project extra.
- Added a versioned migration runner with checksum drift detection, advisory locking and per-migration transactions.
- Added initial business schemas: `market`, `bonds`, `strategy`, `trading`, `backtest`, `audit`.
- Added a standalone migration CLI: `python -m infrastructure.persistence.postgres.migration_runner` (requires `SA_POSTGRES_DSN` or `--dsn`; install the optional driver with `pip install -r requirements-postgres.txt`).
- Added migration-control tables for batches, source-to-target row identity/checksums, exceptions and restart checkpoints.

These are migration foundations, not a completed database cutover. No production domain tables have been generated yet because source schema and key semantics must come from the real SQLite files.

## Explicitly incomplete gates

1. **Live SQLite baseline:** the repository contains a safe online backup/schema snapshot utility, but the user's actual V1/V2 database files have not been inspected in this environment. Exact table counts, indexes, duplicate business keys, orphan references, ledger totals and query hotspots remain unverified.
2. **PostgreSQL table mapping and backfill:** pending the live source reports. Do not invent source keys, merge same-named tables, or change monetary/quantity semantics without evidence.
3. **Repository purity:** the fusion ledger repository still contains legacy business decisions and orchestration mixed with SQL/transactions. Manual ledger methods also retain some reservation/risk calculations. Continue extracting those policies into Domain/Application before calling the persistence migration complete.
4. **V1/V2 parity:** adding and porting tests is not proof that all V1 features and historical strategies are equivalent. Full functional parity, real database reconciliation and runtime tests remain outstanding.
5. **Runtime validation:** GitHub Actions runs returned failed job conclusions without step records, logs or artifacts through the available repository interface. The failed jobs were retried, but no executable test output was exposed. No claim of passing tests is made.
6. **Legacy cleanup:** do not remove `backend/server`, `backend/stock_analysis`, compatibility facades, SQLite files or historical branches until import-graph, route, Windows startup, V1/V2 parity, migration and rollback gates pass.

## Next execution order

1. Complete the remaining paper-ledger policy/transaction separation and repository concurrency audit.
2. Obtain local safe-copy reports for both SQLite databases; add duplicate, orphan, lineage and ledger invariant checks to the audit tooling.
3. Produce a source-table-to-PostgreSQL mapping and target constraints from the measured schemas.
4. Implement PostgreSQL connection-pool lifecycle and repository adapters behind the existing Application ports.
5. Backfill in restartable batches; reconcile row identity, checksums, balances, frozen funds, FIFO lots, fees, strategy versions and backtest outputs.
6. Run shadow reads and V1/V2 golden regressions; only then cut over to PostgreSQL as the single writer.
7. Finish Windows runtime, API, frontend and performance validation; clean legacy directories only after all gates pass.
