# Mainline migration acceptance and database migration plan

**Baseline:** `main` at `85563ead2268f4da2d3c435f16b783ee1e7f127b` (2026-12-18).


This document is an acceptance ledger, not a claim that migration is complete.
All changes are to be integrated into `main` only after review and executable
verification. The original SQLite databases must remain untouched until a
separate, explicit cutover approval.

## 1. Current confirmed blockers

- The root-level `server/` and `stock_analysis/` directories are absent, but
  `backend/server/`, `backend/stock_analysis/` and `backend/strategy_v2/`
  still contain implementation code. Root relocation is not equivalent to
  layer migration or removal of legacy implementations.
- `backend/ARCHITECTURE.md` describes `backend/server` and
  `backend/stock_analysis` as temporary/legacy packages and says they must be
  absorbed by `app`, `api`, `application`, `domains` and
  `infrastructure`.
- `backend/strategy_v2/application/v1_native_migration.py` explicitly marks
  some imported V1 stateful rules as unsupported/not executable until a
  dedicated evaluator and parity proof exist. An imported strategy record is
  not proof of execution parity.
- Several PRs (#20-#25, #8 and #6) are closed without a merge commit, and
  their heads are stale/diverged from current `main`. However, corresponding
  implementation paths for the Fusion Paper services, Strategy Lab optimization,
  bond detail query, bond announcements and trading rules are present in the
  current main tree. Therefore, PR state alone does not prove feature absence
  or presence: compare source and tests at the behavior level, then transplant
  only verified missing deltas. Never merge these stale branches wholesale.
- The repository has V1/V2 migration code and PostgreSQL migration-control DDL,
  but those artifacts alone do not prove all rows from both SQLite databases
  have been transformed into the intended target schema.
- The last inspected Actions run had jobs with no allocated runner
  (`runner_id=0`, no steps). That is an infrastructure/CI execution gap, not
  a passing test result.

## 2. PR/branch reconciliation queue

| PR | Topic | State | Handling |
|---|---|---|---|
| #25 | Fusion Paper ledger/FIFO | Closed, no merge commit | Main has ledger/repository implementations; audit exact accounting, partial fills, fee allocation and concurrency parity |
| #24 | Strategy Lab optimization Domain | Closed, no merge commit | Main has optimization Application/Domain files; verify behavior and tests |
| #23 | Quote/K-line composition root | Closed, no merge commit | Main has bond detail query and quote composition work; verify provider wiring and K-line behavior |
| #22 | Fusion Paper execution Application | Closed, no merge commit | Main has execution Application/gateway paths; verify exact semantics and tests |
| #21 | Fusion Paper entry decision | Closed, no merge commit | Main has entry decision service; verify policy equivalence and dependency direction |
| #20 | Fusion Paper worker Application | Closed, no merge commit | Main has worker Application; verify lifecycle, idempotency, restart and recovery |
| #8 | Bond announcement collector | Closed, no merge commit | Main has announcement collector files; verify full feature and audit evidence |
| #6 | Exchange-specific trading rules | Closed, no merge commit | Main has trading-rule files; verify exchange semantics and regression tests |

Merged PRs #18, #10, #9 and #5 are historical integration points, not proof
that later architecture and parity work is complete.

## 3. Required architecture completion

Run the static import/layer inventory before moving or deleting packages:

```powershell
python scripts/audit_backend_architecture.py `
  --root . `
  --output data_cache/migration-audit/backend-architecture.json
```

The report counts Python files by backend package and lists absolute imports
from legacy package prefixes, grouped by the importing layer. It is deliberately
read-only. Dynamic imports, runtime `sys.path` changes and plugin loading still
require runtime verification; do not use this report alone as deletion approval.

1. Build a module ownership/import inventory for all Python packages.
2. Move FastAPI construction, startup/shutdown and dependency composition into
   `backend/app`; keep HTTP/WebSocket transport in `backend/api`.
3. Move use-case orchestration out of routers, legacy service modules and
   repositories into `backend/application`.
4. Move pure business rules/models into `backend/domains`.
5. Keep SQL, SQLite/PostgreSQL adapters, Redis, providers, filesystem and
   scheduler implementations in `backend/infrastructure`.
6. Absorb `backend/strategy_v2` by layer; it must not remain a peer root.
7. Replace compatibility facades only after all in-repository and supported
   external imports are inventoried and migrated.
8. Delete legacy packages only after tests, runtime smoke checks and feature
   parity evidence pass.

## 4. V1 feature-parity ledger

Every V1 capability must have a source inventory, target owner, test evidence,
and a parity status: `equivalent`, `different`, `unsupported`, or
`not_a_feature`. No missing entry may be silently treated as equivalent.

Required coverage includes:

- Bond master data, lifecycle, announcements, redemption/putback/maturity and
  exchange-specific trading rules.
- Market data providers, fallbacks, freshness, retries, daily/minute bars,
  underlying-stock/index data and shared as-of semantics.
- Indicators and definitions (including KDJ warmup, MACD, BOLL, turnover ratio
  semantics and multi-timeframe alignment).
- Selection scoring, exactly-ten selection contract, exclusions, explanations
  and immutable selection snapshots.
- Buy/sell/risk strategies, stateful intraday habits, multi-tranche entries,
  cooldown/re-entry and next-executable-bar semantics.
- Backtests, paper simulation, manual orders, partial fills, frozen cash,
  fees/slippage, cancellation/expiry/restart recovery and idempotency.
- FIFO lots, partial-sale fee allocation, realized/unrealized P&L and ledger
  reconciliation.
- External broker order/fill identity mapping and mismatch reports.
- Risk gates, limits, pre-trade evidence, drawdown, liquidity, suspension,
  call/expiry and execution readiness.
- Review reports, missed-buy/sell analysis, loss classification, decision
  traces, MFE/MAE and K-line replay.
- Frontend navigation, strategy workbench, account/order ledger, charts,
  keyboard controls, incremental history loading and API compatibility.

## 5. Database migration contract

The two SQLite databases remain separate logical sources:

- V1 operational/source database: `data_cache/store.db`.
- Strategy V2 database: `data_cache/strategy_v2.db`.

Do not merge them by convenience. First inventory the real schema and data.
The new read-only inventory command is:

```powershell
python scripts/audit_legacy_databases.py `
  --store-db data_cache/store.db `
  --strategy-db data_cache/strategy_v2.db `
  --output data_cache/migration-audit/database-inventory.json `
  --strict
```

The command is intentionally read-only. It records object definitions, table
row counts, columns, indexes, foreign keys, schema fingerprints, SQLite
integrity and foreign-key checks. Run it against the user's actual files in
their Windows environment; no database file is available to this GitHub-side
change, so no real row counts or data-loss claim is made here.

Before implementing a write migration, produce and review a table/column
mapping for every source table. Each mapping must specify target table,
transformation, null/default behavior, key strategy, conflict behavior,
relationship preservation, and reconciliation query.

The eventual migration runner must provide:

- SQLite Backup API snapshot before reads; never mutate source DBs.
- A stable source fingerprint and per-row source checksum.
- Batch ledger, row map, exception ledger and per-table checkpoints.
- Idempotent upserts keyed by source database/table/primary key.
- Explicit transactions and safe restart after interruption.
- Dry-run mode and bounded batch sizes.
- Referential-order handling and deferred relationship reconciliation.
- Exact count/hash reconciliation where byte identity is expected; documented
  semantic reconciliation where schemas differ.
- Separate rollback of target batches; never destructive rollback of source.
- Post-migration application read/write smoke tests on a copy before cutover.

PostgreSQL migrations `0007`-`0010` currently define migration control,
row mapping, exceptions and checkpoints. They are infrastructure only; they
must be connected to an actual, tested SQLite-to-target data mover before a
PostgreSQL data migration can be called complete.

## 6. Release gates

A migration stage is complete only when all applicable gates pass:

- Unit and integration tests execute on allocated CI runners.
- Backend pytest and frontend production build pass.
- Windows startup and API smoke tests pass.
- Database inventory and integrity checks pass on actual database copies.
- V1/V2 same-input parity tests cover representative and edge-case datasets.
- Paper ledger invariants reconcile: cash, frozen cash, positions, FIFO lots,
  fees, fills and realized P&L.
- Migration can be rerun without duplicate rows and resumed after interruption.
- Old-package import scan is empty except explicitly approved shims.
- The old package deletion commit contains no business-logic loss.

## 7. Execution order

P0 syntax repair and executable baseline -> P1 legacy-import/layer convergence ->
P2 independent-database inventory, mapping and migration runner -> P3 V1/V2
behavioral parity -> P4 full regression -> P5 legacy cleanup. Do not skip ahead to deleting legacy packages or switching databases.


## 8. P0 source fixes and runner evidence (2026-12-17)

- Commit `f1209fa4fbbd5ca9677dcc45d2ac1ab1122230c4` adds the missing
  `sqlite3` import in `backend/stock_analysis/strategy_run_ledger.py`.
  Its `ensure_schema()` defines a nested migration callback annotated with
  `sqlite3.Connection`; without the import, the callback definition can raise
  `NameError` before the schema transaction executes. Existing
  `tests/test_strategy_run_ledger.py` exercises this path through account
  initialization, but the test has not yet run successfully in an allocated
  environment.
- The push workflows for that commit were run and rerun:
  - CI run `50115010093` (Ubuntu backend and frontend).
  - Windows compatibility run `50115009978`.
  Both attempts ended with failure conclusions, but every job reported
  `runner_id=0`, an empty runner name and `steps=[]`; the job-log endpoint
  returned no log blob. This is runner/Actions execution evidence only, not
  evidence that the code or tests failed.
- The architecture audit now also treats bare `strategy_v2.*` imports as
  legacy peer-root imports, in addition to `backend.strategy_v2.*`. The
  regression fixture covers both `stock_analysis.*` and
  `strategy_v2.*` imports. These new audit tests also await an actual runner.


## 9. Historical strategy-reference fail-closed audit (2026-12-18)

- Historical migration now reports malformed top-level strategy versions and
  malformed nested JSON strategy references (including missing, non-integral,
  zero or negative versions) separately from genuinely unbound archive rows.
  Such rows remain preserved in the immutable raw archive, but they prevent
  `all_historical_links_resolved` from becoming true.
- The batch reconciliation additionally requires the number of history
  manifest records and emitted history result records to equal the source
  table row-count total. This closes a false-green path where an incomplete
  extraction could otherwise be counted as fully accounted.
- Regression coverage was added for malformed top-level versions, malformed
  iteration versions, nested JSON references without versions, and the
  reconciliation fail-closed behavior. These tests have not yet executed on a
  real runner.
- Latest workflows for commit `f81a3dfb89b20ce0f23d2548806fd7acc3948ed6`
  (`50195307315` CI and `50195307425` Windows compatibility) again ended
  before any step ran: all jobs reported `runner_id=0`, empty runner names
  and `steps=[]`. This remains an Actions runner allocation/configuration
  blocker, not a passing or failing code-test result.


## 10. Ledger reservation and market-data fallback audit (2026-12-18)

- Fusion Paper V1 accounting remains weighted-average cost accounting. The
  V2 trade reconstructor uses FIFO lots; these are distinct historical
  semantics and must not be silently rewritten into one model.
- `enqueue_paper_exit_order` previously read the open position and summed
  pending sell reservations before opening a write transaction. Two workers
  could therefore reserve the same position concurrently. It now begins an
  immediate SQLite write transaction before reading the position, calculating
  unreserved quantity, inserting the sell order and recording lifecycle events.
  Commit/rollback covers the complete reservation operation.
- Added a two-thread SQLite regression test proving concurrent sell-order
  creation cannot reserve more than the open position. Existing tests already
  cover concurrent partial fills, competing partial exits, duplicate fill
  replay, conflicting duplicate economics, restart recovery and atomic fee/PnL
  reconciliation. These tests still require an allocated runner.
- Minute-bar synchronization previously returned immediately on an empty
  Provider response without setting its gap cooldown; when no local bars
  existed, the cooldown guard was also skipped. Empty windows now preserve
  local data, set cooldown, and honor cooldown even when the local page is empty.
  Added a regression test for repeated empty-window calls.
- Existing coverage includes keyset K-line pagination, bounded first-page
  synchronization, no full-history reads in page mode, three-provider contract
  checks, V1 point-in-time context construction, V2 decision-runtime gates,
  backtest-run evidence persistence and V1/V2 execution-adapter parity.
- At this audit point, index daily-history had two single-source paths; the
  `IndexDailyHistoryService` path has since gained EastMoney -> Sina -> Tencent
  fallback. The legacy `bonds.fetch_index_daily` compatibility path still uses
  only the AKShare Sina endpoint and has not yet been consolidated into that
  Application service.
- CI was retried after the ledger and market-data commits. Latest runs
  `50196932535` (Ubuntu backend/frontend) and `50196932439` (Windows)
  completed with failure conclusions, but their jobs again report
  `runner_id=0`, empty runner names and `steps=[]`. No test or build command
  executed; no code-level pass/fail conclusion can be drawn.
- Current baseline is not release-accepted: local Windows startup, full pytest,
  frontend build, actual SQLite inventory/reconciliation and same-input V1/V2
  parity remain pending. Legacy package cleanup remains blocked.


## 11. Read-only source migration and relationship completeness (2026-12-18)

- A deeper transaction-boundary audit found that the normal V1
  `store.connect()` is not a read-only connection: first connect configures
  WAL, creates base tables and applies additive schema migrations. Historical
  import, source inventory and some V1 strategy importers previously called
  this path (including indirectly through `strategy_set_store.list_versions()`).
  That could alter the source database schema during what was described as an
  inventory/migration read.
- Added `open_v1_source_readonly()`: it requires an existing source file,
  opens SQLite with `mode=ro`, enables `query_only` and pins a single read
  transaction. The V1 audit, saved StrategySet import, Fusion version import,
  Paper preset matching and historical archive import now use this path.
  Missing legacy tables are reported as absent/zero-row sources; migration code
  no longer creates them in the V1 file.
- Added regression tests for read-only DDL rejection, source schema preservation
  during historical import and source schema preservation during inventory.
  The migration-runner empty-source fixture now explicitly creates an empty
  SQLite file; the migration reader itself must not create it.
- Historical relationship audit now checks explicit `trade_id` references:
  `rs_fill` and `rs_position` require a corresponding `rs_trade`; a
  non-null `rs_order.trade_id` must also resolve. Missing/dangling targets are
  surfaced in the history result and make historical-link acceptance false.
  Valid trade edges remain idempotently archived. Added a dangling-fill
  regression test.
- Fusion Paper order creation now rolls back the order row if lifecycle-event
  persistence fails; this complements the atomic exit-quantity reservation
  transaction and its concurrency test.
- These are source-level changes and regression tests only. GitHub Actions on
  current main `ce94ae7f639f49e502b091fceb138bccdd0ee5ee` again failed before
  execution: run `50197997587` (Ubuntu backend/frontend) and run
  `50197997461` (Windows) report `runner_id=0`, empty runner names and
  `steps=[]`. No tests have executed on those jobs.
- The real Windows database files, their live WAL state, source row counts,
  actual migration reconciliation, full backend/frontend regression and
  same-input V1/V2 execution parity remain unverified. Do not clean legacy
  implementation directories or declare migration acceptance.

## 12. Runtime, API, pagination and parity review (2026-12-18)

- V2 backtest service coverage includes server-built execution contexts,
  preflight-block persistence, environment/database failure categories,
  research-only snapshots, out-of-sample freeze checks and completed-report
  review handoff. The point-in-time context builder has regression coverage
  for provenance, missing mappings, malformed market ticks/profile history,
  risk resolver failures and finite risk-state validation.
- Decision-runtime tests cover exact approved snapshots, partial valid
  snapshots, unknown risk, unclosed bars, next-executable-bar fills, paper
  ledger integration, single-trade loss gates, exits under unavailable
  selection/opening state, native-contract gates and candidate-pool snapshot
  identity.
- Important parity boundary: current real V1/V2 execution parity tests compare
  one bar's executable quantity, price and fee, plus a volume-provenance
  divergence case. They explicitly do not claim multi-bar order-lifecycle
  equivalence. A same-input end-to-end V1/V2 decision/backtest comparison
  (selection, signal, next-bar fill, partial fills, fees, FIFO/weighted-average
  accounting and review outputs) is still missing.
- K-line pagination tests cover primary-key keyset cursors, daily cursor pages,
  15-minute aggregation, bounded initial synchronization, no full-history read
  in page mode and no full-history fallback for large gaps. Market-data provider
  contract tests cover the three registered adapters and normalized bars.
- FastAPI query declarations in the inspected V1 backtest and V2 routers use
  explicit defaults or required parameters; no recurrence of the earlier
  Query default issue was found in those files. V1 route services are
  composed through `app.dependencies`; V2 service wiring is through the
  strategy composition root. These source checks do not replace startup/API
  smoke tests.
- Index daily K-line synchronization now tries EastMoney -> Sina -> Tencent,
  filters fallback data to the requested date window, and retains local bars if
  all providers fail. Regression tests cover EastMoney exception, empty response,
  Sina failure and Tencent fallback. The legacy `bonds.fetch_index_daily` path
  remains a single-source compatibility path. Empty minute windows now have a
  cooldown, but full provider-failure, failover-order and stale-data behavior
  still needs executable tests across bond, stock and index daily/minute paths.
- Latest mainline Actions runs `50198424605` (Ubuntu backend/frontend) and
  `50198424523` (Windows) still have no runner allocation or executed steps.
  No pytest, frontend build, Windows startup, API smoke or database-backed
  parity test has run in this environment.
- Do not treat source-level regression additions as test passes. Keep
  `server`, `stock_analysis` and `strategy_v2` implementation directories
  intact until a real runner and the actual Windows database copies are
  available and every release gate in section 6 passes.
## 13. Index daily failover follow-up (2026-12-18)

- `IndexDailyHistoryService` now accepts an ordered fallback list and tries
  EastMoney first, then Sina, then Tencent. Empty or malformed provider windows
  are treated as failed attempts; returned fallback bars are normalized and
  restricted to the requested date interval. If every source fails, existing
  local bars are retained.
- The Application composition root wires the Sina and Tencent Infrastructure
  adapters for index daily K-line history. Tests cover EastMoney exception,
  empty EastMoney response, Sina exception, and Tencent success. These tests
  have not executed because Actions jobs still receive no runner.
- The separate legacy `bonds.fetch_index_daily(code)` function still calls the
  AKShare Sina endpoint directly. It remains to be consolidated or given the
  same failover policy; do not claim all index daily paths have equivalent
  resilience.