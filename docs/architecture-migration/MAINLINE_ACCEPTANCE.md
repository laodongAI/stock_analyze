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
- Important parity boundary: the single-bar execution adapter remains a
  separate narrow test. Added `full_replay_parity.py` to orchestrate the real
  five-domain V1/V2 decision adapters for an ordered multi-Bar replay, then
  compare order lifecycle events, aggregated partial fills, economic ledger
  outcomes and review payloads under one frozen input fingerprint. The
  comparator deliberately preserves V1 weighted-average and V2 FIFO lot
  semantics and compares economic outcomes rather than claiming lot-method
  equivalence. It requires captured V1/V2 lifecycle, fill, ledger and review
  evidence; automatic loading/running against the user's live Windows database
  and production strategies is not yet wired or executed.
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
  all providers fail. The legacy `bonds.fetch_index_daily` entry now delegates
  to this Application service; its CSV cache remains only a local seed path.
  Full-history compatibility reads are assembled through bounded exclusive
  cursor pages, not a full-table query. Per-index 60-second cooldown prevents
  repeated provider-failure storms. Added tests for failover order, cursor
  stitching, and per-code cooldown. These remain unexecuted until CI runner
  allocation is restored. Other bond/stock/index provider-failure and stale-data
  behavior still needs executable regression coverage.
- Added a minimal `runner-probe.yml` with one-step Ubuntu and Windows jobs,
  using `ubuntu-latest` and `windows-latest`, no checkout, no dependencies and
  no secrets. On main `1300f8d7a240723296b793c2585c43a5b7ce42e6`, probe run
  `50200055082` failed for both platforms before the first step: runner IDs
  are 0, runner names are empty and `steps=[]`. The normal CI run
  `50199783068` and Windows run `50199783131` show the same pre-run failure.
  This rules out application code, package installation and the current
  workflow's build/test commands as the cause of these particular failures.
  The repository is private and both standard hosted runner labels fail; the
  exact account/repository reason (billing/spending limit, policy restriction
  or GitHub-side scheduling) is not exposed in the accessible job payload.
  GitHub's public status page currently reports Actions operational, with no
  active incident matching these run times. The account owner must inspect
  the failed-job annotation and account Billing/Actions usage/payment status,
  then contact GitHub Support if no actionable annotation is shown.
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
- The legacy `bonds.fetch_index_daily(code)` function has now been consolidated
  onto `IndexDailyHistoryService`; its prior direct AKShare fetch was removed.
  It retains the CSV cache as a seed only.

## 14. Full replay parity and CI runner isolation (2026-12-18)

- Added `backend/strategy_v2/application/full_replay_parity.py`. It requires a
  SHA-256 input fingerprint for the market snapshot, strategy parameters,
  ordered Bar sequence, execution parameters, trade inputs, event inputs and
  review settings. It validates the Bar sequence hash and strict timestamp
  ordering, then invokes the existing real five-domain V1/V2 combo parity
  adapters for every Bar under the same approved suite and market snapshot.
- The replay comparator additionally reconciles stable order lifecycle keys,
  aggregates multiple partial fills by stable execution-event key, compares
  quantity/effective price/fees, compares economic ledger fields and compares
  complete review payloads. Missing order/fill/ledger/review evidence produces
  `not_proven`, not a false pass. V1 weighted-average and V2 FIFO accounting
  methods are explicitly kept separate; only economic outcomes are compared.
- Added `tests/strategy_v2/test_full_replay_parity.py` for multi-Bar replay,
  partial-fill aggregation, fill divergence, missing evidence, duplicate Bar
  timestamps and forged/missing fingerprints. Added index daily tests for
  cursor stitching and provider cooldown. These tests are authored but have
  not executed.
- Legacy `bonds.fetch_index_daily()` now seeds the shared store from its old
  CSV cache when needed, then delegates to `IndexDailyHistoryService.fetch_history`.
  The latter syncs once and assembles historical data with exclusive keyset
  cursor pages. The old direct AKShare network path has been removed.
- CI isolation probe `.github/workflows/runner-probe.yml` runs only a single
  echo command on Ubuntu and Windows hosted runners, without checkout or
  dependencies. Run `50199783170` shows both `ubuntu-latest` and
  `windows-latest` jobs failed before execution with `runner_id=0`,
  empty runner names and no steps. Mainline CI run `50199783068` and Windows
  run `50199783131` have the same signature on `ubuntu-24.04` and
  `windows-2022`. Re-running earlier failed jobs did not resolve it.
- The GitHub Status page currently shows Actions operational and no active
  incident matching these run timestamps. The repo is private. The available
  GitHub integration cannot read billing/usage settings or the pre-run check
  annotations, so it cannot determine whether this is an Actions spending
  limit/payment restriction, repository/account policy, or a GitHub-side
  runner dispatch issue. The next diagnostic must be performed by the account
  owner in the failed job summary and account Billing/Actions usage page; if
  no reason is displayed, send the run/job IDs and timestamps to GitHub Support.
- Do not rerun the full suite repeatedly until the minimal probe obtains a real
  runner. Do not remove `runner-probe.yml` until runner allocation is stable.
  Do not clean legacy directories until the full replay and live DB migration
  acceptance gates have actually run and passed.


- Follow-up facade regression: `tests/test_bonds_application_facades.py`
  now asserts that legacy `fetch_index_daily()` delegates to the shared
  Application history service while preserving its DataFrame return shape.
  Latest source commit is `ca623af2fbf9db3f26c417b63bed56ff82bd5c34`;
  its Ubuntu, Windows and minimal runner-probe workflows again show
  `runner_id=0` and empty steps. The source changes remain unexecuted.


- The documentation-only baseline update itself triggered fresh runs on
  `1699d60223d0b1b3dce6a22f37ac8a75b4435498`: probe `50200097664`,
  Ubuntu CI `50200097590`, and Windows `50200097548`. The minimal probe
  again completed with both hosted jobs at `runner_id=0`, empty runner names,
  and no steps; the CI jobs likewise did not execute.


- Index daily failover now also rejects a provider window that contains bars
  but does not reach the latest expected trading date; the service continues
  to the next provider instead of treating stale history as a successful sync.
  Added a regression test for stale EastMoney data falling through to Sina.
- Latest source commit `db81400fccd79c3a73a0445b593d9dd3643b9b3b` triggered
  probe `50200360859`, Ubuntu CI `50200360928` and Windows CI
  `50200360989`. All jobs again have `runner_id=0`, empty runner names and
  no steps. Re-running the minimal probe on the preceding main commit did not
  change that outcome.


## 2026-12-18 — Same-input replay and paper-ledger lifecycle capture

- Added `backend/strategy_v2/application/same_input_replay.py`.
  - Canonical SHA-256 fingerprints are now derived from the actual market snapshot, strategy parameters, ordered Bar sequence, execution parameters, trade inputs, event inputs and review settings.
  - `SameInputReplayService` is the application execution entry: it gives independent copies of the same frozen input to injected V1/V2 runners, requires both runners to attest to the exact fingerprint, requires one matching five-domain component case per Bar, and forwards the resulting order/fill/ledger/review evidence to the full replay comparator.
  - This is an executable runner contract, but concrete production V1/V2 runner factories are not yet wired. Do not describe the complete historical replay as end-to-end runnable until those factories are connected to the real V1/V2 execution engines.
- `FusionPaperReplayEvidenceCollector.collect()` now captures Fusion Paper orders, append-only order events, partial fills, no-fill records, decision events and linked positions. It checks persisted order fill totals and reports evidence coverage. Current persisted positions are explicitly labelled as current-state snapshots, not point-in-time historical positions.
- `FusionPaperReplayEvidenceCollector.collect_manual()` captures manual-paper orders, fills, stop fills, account/position snapshots and stop-protection events. It never invents lifecycle transitions when old rows lack persisted evidence.
- Manual Paper now creates `fusion_manual_order_event` and appends order creation, partial/full fill, cancel and expiry transitions inside the same SQLite transaction as each order mutation. The event carries requested, filled and remaining quantities. Manual stop fills append to the existing stop-event stream.
- Existing manual-paper history predating this schema remains unproven unless its event stream can be reconstructed from immutable source records. The collector deliberately reports this gap rather than fabricating a complete lifecycle.
- The multi-Bar comparator now validates monotonically increasing per-order event sequence, timestamps, cumulative fills, remaining quantity, requested-quantity reconciliation and terminal-state transitions. A lifecycle that regresses across Bars or changes after a terminal state is rejected.
- Added targeted tests for fingerprint agreement, missing runner evidence, Fusion Paper decision/order/fill capture, manual-paper lifecycle coverage, append-only event quantity consistency and cross-Bar order-state regressions.
- These tests have been authored but have not executed: the last confirmed CI attempt associated with commit `340ad61d80189d1a07eba4e5b7d86836b082ad19` returned zero workflow steps for Ubuntu, Windows and the minimal runner probe. Later commits have not yet produced an inspectable workflow run through the connected GitHub API. No test pass is claimed.
- The V1/V2 historical SQLite row-count, referential-integrity and duplicate-import reconciliation remains blocked on access to the user's two live database files. Keep both databases separate and retain all legacy directories until the parity and migration gates pass.


## 2026-12-18 — Production engine adapters and replay-input identity

- Added `production_replay_adapters.py`:
  - `LegacyV1StrategySetReplayAdapter` invokes the real V1 `legacy_strategy_set_engine.replay()`, captures its persisted sink stream, and normalizes order snapshots, partial fills, final weighted-average account economics and review inputs.
  - `V2BacktestReplayAdapter` invokes the real V2 `BacktestRunner.run()`, then captures its append-only account events, orders, fills, final account economics and FIFO trade reconstruction.
  - The native feature/context builders remain injected contracts. This avoids inventing a lossy conversion between V1 pandas CodeData and V2 DecisionContext. Both builders must derive their structures from the same frozen replay input.
- Expanded the required replay fingerprint to include:
  - exact immutable four-strategy suite binding;
  - every Bar's five-domain decision component inputs;
  - replay scope (instrument, timeframe, date window, strategy/version and run identity where applicable);
  - the previously required market, strategy, execution, trade, event and review inputs.
  The full replay comparator recomputes the suite-binding, Bar-component and replay-scope hashes before accepting evidence.
- Fixed V1 adapter capture ordering so an order's creation event retains its signal Bar timestamp and later snapshots advance only after the corresponding fill record. V2 adapter uses persisted fill/processed-Bar timestamps instead of wall-clock event creation timestamps.
- The same-input service can now optionally attach persisted Fusion Paper and manual-paper evidence. It sources capture filters from the fingerprinted replay scope and uses persisted V1 lifecycle/fills only when the V1 runner has not supplied its own stream.
- Added adapter-level tests for the actual V1/V2 runner contracts, partial-fill capture, final ledger normalization and mutation of suite/scope/Bar input fingerprints.
- Still not complete: a default production feature/context builder that can reconstruct both engines' native inputs from the two live SQLite databases has not been wired. The two engines are now adapted, but the end-to-end run must be invoked with the same validated market/feature input builders. No local Windows DB or execution environment is available in this session.
- Manual Paper lifecycle rows written after the new schema are append-only. Legacy manual orders without event history remain explicitly unproven; no fabricated history is generated.
- Runner allocation remains blocked. A retry of the minimal probe again completed with empty step lists on both Ubuntu and Windows; no pytest/build steps ran. All newly added tests remain authored but unexecuted.


## 2026-12-18 — Replay lifecycle hardening and production wiring

- Added `create_production_same_input_replay_service()`, which wires:
  - the real V1 strategy-set `replay()` through `LegacyV1StrategySetReplayAdapter`;
  - the real V2 `BacktestRunner.run()` through `V2BacktestReplayAdapter`;
  - optional persisted Fusion Paper/manual-paper evidence capture.
- Both engine adapters independently attest to the same canonical fingerprint. The fingerprint now includes the immutable suite binding, every Bar's shared five-domain decision inputs, and the exact replay scope (instrument, timeframe, time window and strategy/run identity), in addition to market, strategy, execution, trade, event and review inputs.
- The V1 adapter captures order snapshots in sink order and associates later order-state snapshots with the fill Bar that preceded them. The V2 adapter reconstructs order lifecycle from immutable account events and orders events by their Bar timestamps rather than SQLite wall-clock insertion times. Terminal cancel/expiry events now persist the last processed Bar timestamp.
- A shared `review_builder` contract is required to produce comparable V1/V2 ReviewReport payloads. If no builder is supplied, adapters return `review=None`; the full comparator must report review evidence as not proven rather than silently comparing incompatible summary shapes. The builder must preserve V1 weighted-average accounting and V2 FIFO lot semantics while comparing economic outcomes.
- Historical capture now excludes fills and lifecycle events after the requested replay end. Fill totals are reconciled to the latest persisted lifecycle event within the replay window, not to the current order row's cumulative fill count. Current order/account/position rows are explicitly labelled as current-state snapshots, not point-in-time history.
- Manual Paper's new append-only order event table records creation, partial/full fills, cancellation and expiry transactionally; lifecycle validation checks requested/filled/remaining quantities, monotonic progression and fill-total reconciliation. Legacy rows without event history remain not proven.
- Lifecycle timestamps are compared as timezone-aware instants, including when V1 Asia/Shanghai wall-time records and V2 offset-aware timestamps coexist.
- Added 34 targeted test functions across `test_full_replay_parity.py`, `test_same_input_replay.py` and `test_production_replay_adapters.py` and `test_migration_reconciliation.py`. These cover the frozen-input contract, real-engine adapter mapping, lifecycle progression, post-window exclusion, event capture, exact source-version mapping, duplicate imports and fail-closed evidence gaps. They are authored but unexecuted.
- Runner recovery has not been observed: the minimal Ubuntu/Windows probe retry again completed with empty step lists. No Python test, frontend build or Windows startup step has run. Do not infer a pass/fail result for application code from these pre-run failures.
- Remaining work before same-data acceptance: implement and validate the production V1/V2 feature/context builders against the two real SQLite databases, supply the shared complete ReviewReport builder, then run targeted tests and the full backend/frontend/Windows suite when a real runner is allocated. Keep the two SQLite databases separate and retain legacy directories.


## 2026-12-18 — Two-database migration reconciliation tooling

- Added read-only `audit_strategy_migration_databases(v1_database, v2_database)` and Windows CLI `scripts/audit_strategy_migration.py`.
- The audit refuses identical V1/V2 paths and opens both SQLite files in read-only/query-only mode. It reports every table's row count, `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, source history counts (`fusion_strategy_version`, `rs_order`, `rs_fill`, `rs_position`, `selection_snapshot`, `strategy_ledger`), V2 strategy/suite/backtest/paper counts, migration-ledger counts and target metadata source references.
- Source-to-target mapping is accepted only when the V1 `fusion_strategy_version` identity columns can be identified, the target `strategy_versions.metadata_json` references match the exact source ID/version set, there are no duplicate source imports, and a non-empty migration ledger exists. Historical combo/snapshot/order/fill/review linkage remains a separate acceptance gate and is deliberately reported as not proven.
- The tool does not migrate, update, vacuum, merge or otherwise mutate either database. It does not treat row-count equality as proof of semantic parity.
- Windows invocation after confirming the configured V2 database path:
  `python scripts/audit_strategy_migration.py --v1-db <existing-V1-store.db> --v2-db <configured-V2-strategy.db> --output data_cache/strategy_migration_audit.json`
- Added four tests for exact source mapping, duplicate import detection, missing migration ledger and refusal to reuse one database path. These tests are authored but have not run because the hosted Runner has not executed any workflow step.
- This tooling is ready for the real two-file audit, but no real database report is claimed: this session cannot access the user's local Windows SQLite files.


## 2026-12-18 — Static strategy-source inventory and immutable manual events

- Extended the read-only migration audit to parse (without importing or executing) the V1 `strategy_set_presets.PRESETS` and `strategy_lab.STRATEGIES` source definitions. It reports their IDs and unmapped IDs separately from database row counts.
- The audit now compares exact V1 `fusion_strategy_version` ID/version keys with V2 strategy-version metadata references and with source ID/version keys in the non-empty migration ledger. Mapping is not marked proven if any source row is unmapped, any target reference is unknown, the ledger is missing/empty, or a source version is referenced by more than one target version.
- Manual Paper order lifecycle records now have SQLite triggers preventing UPDATE and DELETE. Order mutation and event insertion remain in the same transaction.
- The real DB report and all test results remain pending execution on the user's Windows environment or a functioning hosted Runner.


## 2026-12-18 — Cross-engine stable order identity

- V1 random/persisted order IDs and V2 account order IDs are not assumed to match. Both adapters now derive a canonical order key from instrument, side and the timezone-normalized signal Bar timestamp; raw engine order IDs remain attached for traceability.
- Fill aggregation uses the canonical order key, allowing partial fills to be compared across engines even when their internal order IDs differ. If an engine emits multiple indistinguishable orders for the same instrument/side/signal Bar, the adapter fails closed instead of guessing an ordinal match.
- Added adapter assertions that V1 and V2 derive the same canonical key from equivalent signal Bars.


## 2026-12-18 — Same-input execution parity safeguards

- The shared canonical order-key function is now used by both production adapters and both persisted evidence collectors. Engine-generated UUIDs are retained as trace IDs but are not used as cross-engine comparison keys.
- V1 strategy-set account capital must exactly match the shared `trade_inputs.starting_cash`; the adapter rejects a mismatched legacy account instead of silently comparing different starting capital.
- V1 selection cadence and cost scale/model ID, V2 execution model ID/participation/slippage/fee settings, custom order-sizer identity and shared ReviewReport builder identity are all required in the fingerprinted input contract.
- Production data/context builders must attest to the exact replay fingerprint and are rejected if they mutate the frozen input package. The V1 builder returns `data_by_code` plus the fingerprint; the V2 builder returns contexts, next-Bar data and the fingerprint.


- The migration audit CLI exits with code 3 for database integrity/foreign-key/duplicate-reference failures, code 2 when technical integrity is clean but source mapping/static migration/historical linkage is still unproven, and code 0 only when every declared migration acceptance gate is proven.


- The two-database inventory also reports V1 Fusion Paper and manual-paper account/order/event/fill/no-fill/stop tables, and V2 paper account/position/order/fill/ledger tables. This makes ledger-history row counts visible alongside the strategy-version and backtest/snapshot counts.


- The V1 Fusion Paper `fusion_paper_order_event` stream now also has SQLite UPDATE/DELETE guards, matching the new manual-paper event immutability policy.


- Added a database-level regression test proving V1 Fusion Paper order lifecycle rows reject UPDATE and DELETE, not merely application-level mutation.


- Persisted evidence capture now provides `read_only_sqlite_connection_factory(path)`, which opens a dedicated read-only connection for each capture. Do not pass the V1 thread-local `store.connect()` function to the collector; closing that shared connection could disrupt the running service.


- A regression test also verifies the replay evidence connection factory returns independent read-only SQLite connections and refuses writes.


## 2026-12-18 — Production replay data builders and exact-window execution

- Added a concrete V1 data builder that constructs the legacy `CodeData` decision frame from a frozen `market_snapshot` (bond, stock, index and execution OHLCV). It validates timezone-aware timestamps, OHLC consistency, strict timestamp ordering, exact requested Bar coverage and excludes post-window data.
- V1 replay now accepts an exact `decision_timestamps` allow-list. The adapter retains pre-window rows for indicator warm-up but only executes on the exact frozen decision Bars; this prevents warm-up history from silently becoming additional trading sessions.
- Added a concrete V2 context builder around the existing read-only `V1BacktestContextBuilder`. It checks every context timestamp and source OHLCV against the frozen bond bars, plus optional source-revision attestations. The production factory uses this builder by default.
- The V2 adapter independently rejects contexts with a different Bar sequence, symbol, timeframe, run ID, snapshot ID, or non-backtest/unclosed/as-of-misaligned context. Future execution Bars must be closed and strictly later than their signal Bar.
- Added five regression tests for V1 frozen-market construction, missing Bars, V2 context attestation, OHLCV divergence and default builder wiring. The targeted suite now contains 40 test functions across four files; authored only, not executed.


- Same-input parity now requires explicit bond, stock and index OHLCV snapshots plus source revisions. The V2 SQLite context builder verifies historical stock/index mappings and all three source revisions against that frozen package; it rejects missing auxiliary evidence rather than silently comparing different market contexts.
- The frozen-market V1 builder rejects naive timestamps instead of interpreting them as UTC.


## 2026-12-18 — Selection evidence is now an explicit full-replay gate

- V1 replay adapter captures the actual `pool` event (selection Bar timestamp, candidate count and ordered selected codes) from the production Session sink.
- V2 replay adapter captures native selection evidence from each persisted BacktestRunner decision.
- Full replay parity now compares the two engines' selected top-10 codes, candidate counts and market snapshot IDs at V1's configured selection cadence. V2's additional per-Bar selection evaluations are not mistaken for extra V1 selection sessions.
- Missing or incomplete top-10 evidence yields `not_proven`; a different complete top-10 list yields `diverged`. Neither can be silently accepted as parity.
- Important remaining limitation: the current V1 frozen OHLCV builder creates one execution symbol, so its V1 pool evidence will be incomplete (<10) and correctly remain unproven. The V2 BacktestRunner also currently rejects multi-symbol execution. Full portfolio replay acceptance still requires a true multi-symbol V1 candidate data package and a shared-cash multi-symbol V2 runner; this work has not been claimed complete.


- Selection parity is part of the overall full-replay acceptance status. A missing V2 snapshot at a V1 selection Bar is classified as `insufficient_data/not_proven`; it is not mislabeled as a strategy divergence. A complete but different top-10 list is a real divergence.
- Latest hosted CI/probe attempt for code commit `cc9d246bdef4afd66b2e1e0255f2dcbd0bc74c26`: Ubuntu backend, Ubuntu frontend, Windows backend and both minimal runner probes all terminated with empty step lists. No checkout, test, typecheck or build step ran. The runner allocation blocker remains unresolved.


- Adapter regression fixtures now exercise both production selection-capture paths: V1 Session `pool` sink events and V2 native selection evidence from BacktestRunner decisions. Selection snapshot timestamps are normalized to UTC before cross-engine matching, so equivalent Shanghai and UTC representations are not treated as different Bars.
- Latest CI attempt after this code update: runs `50220210229` (Ubuntu backend/frontend) and `50220210260` (Windows backend) all ended before the first step; the job step lists are empty. This is runner provisioning failure evidence, not a pytest or frontend build result.


- Cross-engine lifecycle timestamps are normalized to UTC before event comparison. This preserves identity when V1 emits Asia/Shanghai wall-clock timestamps and V2 emits UTC timestamps for the same completed Bar. A regression fixture covers the equivalent +08:00/+00:00 sequence.


## 2026-12-18 — V1 order lifecycle event timestamps

- V1 Session now emits an explicit `event_at` for order creation/upgrade, partial fill, fill completion, cancellation and expiry. The replay adapter prefers this timestamp over the original signal timestamp.
- V1 lifecycle states are normalized to the same event vocabulary as V2: pending with zero fills -> `created/open`; pending with fills -> `partial/partial`; terminal states retain their explicit status.
- A fully completed V1 fill now emits one terminal order snapshot rather than an intermediate zero-remaining pending snapshot followed by a terminal duplicate.
- Both V1 and V2 adapters reject fills that occur at or before their signal Bar or after the final frozen replay Bar.
- The adapter fixture now includes three decision Bars so its two partial fills are both inside the declared replay window. Runner allocation remains unavailable: the latest Ubuntu, Windows and minimal probe jobs still have no execution steps.
