# Backend migration inventory and baseline

> Snapshot: 2026-12-15
> Branch: `main`
> Inspected commit: `1757b72cb5cfbbb9382dbb45b10199f006e38031`
> Status: P1 API/application relocation and P2 extraction are in progress. Root duplicate source trees have been retired to import shims; P2-1 runtime verification and P2-2 shared asset-history pagination are still open. Full pytest, frontend build, Windows startup and database-copy baselines remain unverified.

## 1. Executive findings

The repository currently contains three backend implementation areas under `backend/`:

- `backend/server/`: FastAPI application assembly, authentication, lifecycle, HTTP routers and a committed frontend `dist/`.
- `backend/stock_analysis/`: the legacy mixed-responsibility application package (market data, SQLite store, cache, indicators, bond lifecycle/risk, strategy, trading, backtest, EastMoney integration, reports and operations).
- `backend/strategy_v2/`: a second, independently layered strategy subsystem with API, domain, application, indicators and infrastructure.

The repository root no longer contains duplicate implementations under `server/` or `stock_analysis/`. Each root package is now a minimal `__init__.py` compatibility shim that redirects imports to the canonical package under `backend/`. The actual FastAPI implementation and legacy mixed domain package remain under `backend/server/` and `backend/stock_analysis/` while their responsibilities are being extracted.

### Duplicate source audit (historical comparison; cleanup completed)

The earlier comparison found 114 root Python files (20 under `server/`, 94 under `stock_analysis/`) and 114 matching backend paths. Of those pairs, 103 had identical Git blobs and 11 differed; the backend versions were reconciled as canonical before removing the root copies. The divergent paths were:

- `server/app.py`, `server/auth.py`
- `stock_analysis/cache.py`, `data.py`, `intraday_combo_job.py`, `log.py`, `ops.py`, `singleton.py`, `source_guard.py`, `store.py`, `strength_scan.py`

The duplicate root source/assets have since been removed. The root shims preserve historical imports and must remain until the final import-graph and runtime compatibility gates pass. Do not delete them merely because no in-repository direct import is found; external launchers and developer scripts may still use those package names.

The committed frontend assets served by FastAPI remain under `backend/server/dist/`; any future asset cleanup must follow the actual static-file and frontend build/deploy workflow.

## 2. Entrypoints and runtime assembly

Current entrypoints and canonical ownership:

- `main_fastapi.py` inserts repository `backend/` into `sys.path` and imports `server.state.main`; `server.state` is now a compatibility module alias to `app.worker_supervisor`.
- `backend/app/main.py` creates the FastAPI app, installs middleware, registers canonical `api.v1` routers, serves `backend/server/dist/`, and defines health/bootstrap/root endpoints.
- `backend/app/lifespan.py` owns the ASGI lifespan boundary and calls `app.worker_supervisor`.
- `backend/app/worker_supervisor.py` owns process-level singleton state and the ordered start/stop/rollback of background services.
- `backend/server/app.py`, `backend/server/state.py`, authentication/helpers/responses and the old router paths are compatibility aliases, not canonical implementations.
- Root `main.py` remains a separate CLI research/backtest entrypoint and imports `stock_analysis.*` after inserting `backend/` into `sys.path`. It must remain functional during the migration.

The application refactor must preserve:
- The single-process constraint and singleton ownership.
- Startup order, idempotency, partial-start rollback and shutdown behavior.
- All existing HTTP routes, authentication behavior, response shapes and static asset URLs.
- Existing runtime data locations under repository-root `data_cache/` and `results/`.

FastAPI now uses an ASGI lifespan context rather than the old startup/shutdown event registration. Its parity tests are committed but still await execution on a real runner.

## 3. Persistence and external infrastructure

Observed persistence configuration and current source state:

- Legacy application storage is centered on `stock_analysis.store` and repository-root `data_cache/store.db`. Its thread-local connection now uses the shared SQLite connection factory while preserving the 30-second timeout, 30-second busy timeout, tuple rows and WAL initialization.
- The V2 strategy store remains a distinct `STRATEGY_V2_DB_PATH` database, defaulting to the working-directory-relative `data_cache/strategy_v2.db`. Ten V2 repositories and six V1 read-only adapters now use the shared connection factory with their previous per-caller connection settings.
- The shared atomic DDL transaction helper now lives under `backend/infrastructure/persistence/sqlite/transactions.py`; the old V2 path is a compatibility alias.
- V1 migration manifest/history/research storage and native migration audit reads also use the shared factory, but their concrete persistence code still sits in application modules and must be moved behind explicit ports/adapters.
- Test fixtures deliberately redirect the legacy store and source-guard state to a temporary directory before importing trading modules.

Remaining P2 inventory: capture real `sqlite_master`, PRAGMA metadata, schema fingerprints and critical-table row counts from safe copies of both DB files; map every schema initializer and transaction scope; verify path selection from both repository-root and alternate working directories. Do not merge the legacy `store.db` and V2 `strategy_v2.db` schemas or change database identity as a side effect of moving Python modules.

## 4. Existing test and CI baseline

- `pyproject.toml` configures Python >=3.10, Ruff, mypy and pytest.
- Pytest uses `tests/`, with `pythonpath = ["backend", "."]`.
- The current tree contains 173 Python test files under `tests/` (including the `strategy_v2` suite).
- CI defines Ubuntu backend tests and frontend typecheck/build; Windows compatibility has a separate workflow now configured to run on every push to `main`, as well as manual and scheduled triggers.

The latest inspected runs (`49463004958` CI and `49463005047` Windows compatibility, commit `48044bfd049481d8817c2050ce192c4ff8335cde`) did not execute any workflow steps. Ubuntu backend, Ubuntu frontend and Windows backend jobs all reported `runner_id=0`, empty `steps`, blank runner names and immediate failure. A Windows job retry on an earlier checkpoint also failed before a step ran. GitHub's public status page currently reports Actions operational, so a global outage is not confirmed; repository/account Actions permission, billing quota or runner provisioning configuration still needs owner-side inspection. This is a runner-allocation/startup failure, not evidence that tests passed or failed. The Windows compatibility workflow now triggers on pushes to `main`.

No full pytest, frontend build, Windows startup, API smoke, DB migration or representative business-flow test has been executed by this inventory operation. Treat all of them as pending until there is a real runner/local execution log.

## 5. Domain and responsibility map (initial classification)

| Existing area | Target ownership | Migration notes |
|---|---|---|
| `server/app.py` | `app/main.py`, `app/middleware.py`, `app/routers.py` | App composition only; keep HTTP contract stable. |
| `server/state.py` | `app/lifespan.py`, `workers/` | Separate lifecycle orchestration from worker implementations. |
| `server/auth.py` | `api/auth/` | Preserve cookie/token behavior and route exemptions. |
| `server/routers/*` | `api/v1/routers/` | Keep routers thin; move business orchestration into application services. |
| `stock_analysis/data.py`, `*_source.py`, EastMoney/Sina/Tencent clients | `infrastructure/market_data/`, `infrastructure/external/` | Provider adapters; preserve source fallback and data-quality semantics. |
| `stock_analysis/store.py`, V2 repositories/schema | `infrastructure/persistence/` | Centralize connection/transaction policy incrementally; preserve DB files and schema. |
| `stock_analysis/cache.py`, indicator caches | `infrastructure/cache/` and market indicator services | Avoid a second cache implementation. |
| Bonds, events, lifecycle and risk | `domains/bonds/` plus application use cases | Separate pure rules from I/O and orchestration. |
| Selection and strategy definitions | `domains/selection/`, `domains/strategy/` | Preserve V1/V2 compatibility and immutable version semantics. |
| Trading, order, fill and ledger | `domains/trading/` plus application services | Preserve state transitions, idempotency, audit and accounting invariants. |
| Backtest, simulation and review | `domains/*` plus shared application runtime | Share decision/execution logic where semantics are equivalent; adapters remain distinct. |
| `strategy_v2/domain/` | `domains/strategy/` | Move only after import/dependency graph is understood. |
| `strategy_v2/application/` | `application/` | Application use cases, not a parallel package root. |
| `strategy_v2/infrastructure/` | `infrastructure/` | Keep repository implementations behind application ports. |
| `strategy_v2/api/` | `api/v1/routers/` or versioned API router | Preserve current `/api/v2/strategy` routes and contracts. |
| `strategy_v2/indicators/` | `domains/market/` + application indicator service | Consolidate with legacy indicator/cache implementations after parity tests. |

This is a responsibility map, not permission to move whole files mechanically. Large mixed modules must be decomposed by behavior and dependency direction.

## 6. Required P0 completion before structural moves

- [ ] Generate a complete import/reference graph for all three backend areas and root-level compatibility shims.
- [x] Reconcile all 11 divergent root/backend Python files and record the canonical version for each.
- [x] Enumerate statically declared FastAPI routes, methods and prefixes (322 routes across 14 routers); runtime response/auth contract smoke tests remain pending.
- [x] Build the initial background worker/start-stop inventory and identify lifecycle gaps; full failure-injection/ownership tests remain pending.
- [ ] Enumerate SQLite files, tables, columns, indexes, triggers, schema versions, migrations and connection owners.
- [ ] Enumerate external data providers, fallback chains, network timeouts, rate limits and cache ownership.
- [ ] Map the strategy V1/V2 assets, versions, combination references, run records, selection snapshots and migration adapters.
- [ ] Capture a real baseline: full pytest, Ruff, frontend typecheck/build, Windows startup and API smoke.
- [ ] Capture representative business-flow and database-integrity evidence.

## 7. Migration gates

1. **P0 — Inventory and baseline:** no destructive moves; complete the checklist above.
2. **P1 — Application/API split:** introduce the new app assembly and API package while retaining compatibility imports. Route and lifecycle parity is mandatory.
3. **P2 — Infrastructure consolidation:** centralize persistence, cache and provider adapters without changing database identity or provider semantics.
4. **P3 — Domain extraction:** split mixed legacy modules into domain rules and application use cases, preserving public behavior.
5. **P4 — Strategy/runtime unification:** consolidate V1/V2 strategy contracts and shared decision/execution flows only after parity evidence.
6. **P5 — Legacy retirement:** remove old packages and compatibility shims only after all import references are gone and the complete acceptance suite passes.

A phase is not complete because files have moved. Completion requires tests and runtime evidence for the behavior affected by that phase.


## 8. Divergent-file reconciliation (completed static comparison)

The 11 differing root/backend Python pairs were compared line-by-line:

- `store.py`, `data.py`, `cache.py`, `intraday_combo_job.py`, `log.py`, `singleton.py`, `source_guard.py`, `strength_scan.py` and `server/auth.py`: the only observed difference in each pair is the filesystem-root calculation adjusted for the extra `backend/` directory level. The backend copy is the correct path form for the new package location; runtime path assertions in `tests/test_backend_package_layout.py` cover the key data/log paths.
- `server/app.py`: backend copy adjusts `BASE_DIR` and `DIST_DIR` to resolve the repository root and `backend/server/dist/` correctly.
- `stock_analysis/ops.py`: this is a substantive divergence, not a path-only change. The backend copy includes additional supervisor/autostart coordination and related state/locking behavior; the root copy is materially older. The backend copy is canonical for continued work. Do not copy the root version over it.

This comparison designated the backend copies as canonical. The duplicate root implementations have since been removed and replaced by minimal import shims. Their final retirement remains blocked on import-graph, CLI, external-launcher and Windows runtime compatibility evidence.


## 9. P1 initial application-composition extraction (historical first slice)

Committed on `main` after the inventory snapshot:

- Added `backend/app/settings.py` for repository/backend/runtime paths.
- Added `backend/app/middleware.py` for performance timing and sensitive-route authentication middleware.
- Added `backend/app/routers.py` for the existing router registration list.
- Added `backend/app/lifespan.py` as the ASGI lifespan adapter around the existing idempotent service supervisor.
- Added `backend/app/main.py` with `create_app()`, health/bootstrap/root endpoints, static asset mounting and the existing exception response.
- Converted `backend/server/app.py` into a compatibility re-export. Legacy `BASE_DIR` and `DIST_DIR` exports remain available.
- Changed `server.state.main()` to retain the process singleton lock while delegating service startup/shutdown to the ASGI lifespan.
- Added `tests/test_app_composition.py` for import compatibility, path invariants and representative route registration.

The implementation deliberately left worker implementations, business routers and the `stock_analysis` package in place. It was the first boundary extraction; subsequent sections below record the later API transport and worker-supervisor moves.

**Verification status:** the CI run triggered by this change (`49297602434`, commit `0c3791367c66abbd81c6b3188d53650187c9879a`) again failed before any job step ran: both Ubuntu jobs report `runner_id=0` and `steps=[]`. No Python tests or frontend build results are available. Treat the new composition code as committed but unverified. The next gate is to obtain an actual runner/local execution and fix any failures before extending the migration.


## 10. P0 static inventories and P1 API/lifecycle extraction (in progress)

### Static inventories added

- `backend/inventory/http_routes.json`: 322 declared HTTP routes across all 14 router implementations (including Strategy V2) now canonical under `backend/api/v1/routers/`. The static inventory contains 322 unique method/path pairs with no duplicate pair detected.
- `backend/inventory/persistence.md`: records the observed legacy `store.db`, V2 `strategy_v2.db`, MongoDB and Redis ownership, core table groups and P2 consolidation risks.
- `backend/inventory/workers.md`: records process workers, start/stop ownership, rollback gaps and P1 lifecycle corrections.
- `scripts/audit_backend_persistence.py`: read-only SQLite schema introspection tool. It reports tables, columns, indexes, foreign keys, triggers, schema hash, journal mode and optional row counts for both DB files. It does not migrate or write to source databases.

### P1 API transport changes committed

- Moved all 13 legacy HTTP router implementations from `backend/server/routers/` and the Strategy V2 router from `backend/strategy_v2/api/router.py` into `backend/api/v1/routers/`.
- Kept each old `server.routers.*` module as a compatibility facade that re-exports the canonical router and delegates missing attributes, preserving the legacy import surface.
- Updated `backend/app/routers.py` to register the canonical versioned API modules.
- Moved stable local authentication implementation to `backend/api/auth/auth.py`; `server.auth` remains a compatibility facade. The default secret path is adjusted to continue resolving to repository-root `data_cache/auth.secret`.
- Strategy V2's 56 routes were also moved into `backend/api/v1/routers/strategy_v2.py`; `backend/strategy_v2/api/router.py` remains a compatibility facade. No V2 endpoint was removed.

### P1 lifecycle corrections committed

- ASGI lifespan is the sole worker shutdown owner; the CLI launcher no longer double-stops workers after Uvicorn shutdown.
- Added a stoppable ops supervisor event/API and closed its start/stop race.
- Added the CB event collector to normal shutdown and shutdown status.
- Added EastMoney position auto-sync and ops supervisor to partial-start rollback.
- Added tests for lifecycle single ownership, worker stop/restart and API compatibility.

### Verification gate

The new tests and static route inventory have been committed but not executed. The latest Actions attempts continue to fail before runner allocation (`runner_id=0`, `steps=[]`). No claim of pytest, Ruff, frontend build, Windows startup or runtime API/DB parity is made. Do not delete the compatibility facades or legacy root packages until a real run and import-reference audit pass.


### Additional P1 transport extraction

- Moved the shared `err()` HTTP response helper to `backend/api/responses.py`; `server.responses` is now a compatibility facade.
- Moved chart/request helpers (`code_error`, `sig_params`, chart payload/tail helpers and related constants) to `backend/api/v1/helpers.py`; `server.helpers` delegates to the canonical implementation, including legacy private attributes.
- Updated canonical routers to import API response/request helpers directly. The lifecycle supervisor no longer imports an HTTP response helper.
- Added compatibility tests for the response and request-helper facades.

The routers still contain some orchestration/business logic and call `stock_analysis` directly. That is intentionally not declared complete: application use-case extraction belongs to the next boundary pass after real tests and API parity validation.


### P0 audit tooling added

- `scripts/audit_backend_imports.py` statically parses backend, tests, scripts and root launchers without importing application code. It emits internal import edges, strongly connected components, parse errors and transitional imports from `server`, `stock_analysis` and `strategy_v2`.
- `tests/test_backend_architecture_audit.py` smoke-tests the import scanner once pytest can run.
- `scripts/audit_backend_persistence.py` captures a read-only schema fingerprint and table/index/foreign-key/trigger metadata from the two SQLite stores.

These tools are committed but have not yet been executed against the user's local checkout or database files. The full import graph and live DB schema snapshots remain evidence gates, not completed inventory results.


### P1 process-lifecycle ownership moved into `app`

- Moved the process-level worker supervisor implementation to `backend/app/worker_supervisor.py`.
- `backend/app/lifespan.py` now calls the canonical app-layer supervisor directly.
- `backend/app/main.py` reads process uptime from the canonical supervisor.
- `backend/server/state.py` is now a compatibility facade for legacy imports.
- The root `main_fastapi.py` remains unchanged and continues to resolve `main` through that facade; the canonical supervisor now imports `app.main` rather than the old `server.app` relative path.
- Compatibility tests cover `server.state`, `server.app` and the root CLI entrypoint.

This completes the P1 ownership move for app assembly, authentication, shared HTTP response/request helpers, router registration and process-level lifecycle orchestration. Business use cases still need extraction from API routers and `stock_analysis`; P1 is not yet fully accepted until tests and API parity evidence pass.


### Current P1 verification checkpoint

- Canonical app layer now contains `main.py`, `lifespan.py`, `settings.py`, `middleware.py`, `routers.py` and `worker_supervisor.py`.
- Canonical API layer now contains local auth, response helpers, V1 request/chart helpers and all 14 route modules (322 statically declared endpoints).
- Legacy `server` modules are module aliases to canonical implementations, preserving object identity and monkeypatch behavior; the Strategy V2 router path is also an alias.
- The worker supervisor returns an ownership flag, so ASGI shutdown only stops workers started by that lifespan.
- Added tests verify module identity, import compatibility, root runtime paths, CLI entrypoint mapping, lifecycle ownership, all route registrations against the 322-route manifest, duplicate-free static inventory, and that `backend/server` contains no business function/class definitions.

Latest CI checkpoint: run `49301420509`, commit `dbdfe7d66974e7d54b3463549dc1a12cb1841610`. Both jobs completed with `runner_id=0` and `steps=[]`; the runner never started. The changes remain **committed but unverified**. The container environment also cannot resolve GitHub, so it cannot clone the checkout for a local test run. No test/build success is claimed.


### P2 slice 1: shared SQLite connection and DDL transaction primitives

- Added `backend/infrastructure/persistence/sqlite/connection.py` and routed all inspected legacy `stock_analysis`, Strategy V2 infrastructure and Strategy V2 application migration SQLite opens through it.
- Preserved per-caller timeout, busy timeout, row factory, foreign-key enforcement, explicit transaction mode, and read-only `mode=ro` / `query_only` behavior. The legacy store remains thread-local; V2 repositories remain per-operation connections.
- Moved the atomic schema-script transaction helper into `backend/infrastructure/persistence/sqlite/transactions.py`; the old Strategy V2 module path remains an alias.
- Centralized the nine Strategy V2 repositories' shared path selection in `paths.py` while preserving explicit path > environment variable > unchanged relative default semantics; no `resolve()` or working-directory change was introduced.
- Added `tests/test_sqlite_persistence_primitives.py` for connection policy, implicit versus autocommit transaction behavior, read-only enforcement, trigger-safe DDL parsing, rollback, path selection, and static prohibition of direct `sqlite3.connect()` calls anywhere under `backend/` outside the shared factory.
- Did not normalize the V2 relative DB path, merge database files, alter schemas, change connection lifetimes, or modify ledger behavior.

P2 slice 1 is source-complete for the inspected modules but not accepted: tests have not executed because GitHub Actions jobs still fail before runner allocation. Next work is to finish the full persistence call-site inventory, inspect repository transaction scopes and extend Unit-of-Work composition only where business operations require shared atomicity.


### P2 slice 1 verification checkpoint

- The nine V2 repositories now use the shared path-selection function as well as the shared connection factory. The exact default remains the relative string `data_cache/strategy_v2.db`; no path resolution was introduced.
- The V1 migration manifest, historical archive, Strategy Lab research-definition store and native migration-audit read path were also switched to the shared connection factory. Their persistence code still resides in application modules and is explicitly marked as transitional until repository ports/adapters are extracted.
- The static connection audit test now scans every Python file under `backend/` and permits direct `sqlite3.connect()` only in the canonical connection factory.
- The legacy store and trading backup now use the shared connection factory. The legacy store's thread-local ownership and tuple row behavior remain unchanged.

Latest CI run for this slice: `49305512379`, commit `d233aec72388897a0e4bdada2541b36925e963f2`. Backend and frontend jobs both terminated with `runner_id=0` and `steps=[]`; no test or build command started. The source changes are committed but remain unverified.


### P2 slice 2: migration repositories and application ports

- Extracted `MigrationManifest`, `HistoricalArchiveRepository` and `ResearchDefinitionRepository` from V1 migration workflow modules into `backend/strategy_v2/infrastructure/v1_migration_repository.py`.
- Moved the native V2 migration-inventory read into the same read-only infrastructure adapter; the application audit use case no longer opens SQLite connections.
- Added application-owned Protocols for migration manifest, historical archive and research-definition persistence. Fusion, history and Strategy Lab migration workflows accept injected port implementations while retaining default SQLite adapters for backwards-compatible invocation.
- Existing application import names continue to re-export the extracted repository classes and exceptions, preserving callers/tests that import the former paths.
- Converted migration repository schema initialization to the shared atomic DDL transaction helper. Historical archive additive columns are checked and altered under a separate `BEGIN IMMEDIATE` lock after base schema creation.
- Added focused tests for manifest digest conflicts, immutable archive records/links, idempotent history edges, research-only definition invariants, runtime Protocol conformance, concurrent schema initialization and DDL rollback on initialization failure.
- Added a static architecture regression test preventing Strategy V2 application modules from importing/calling SQLite connection creation directly.

This slice is committed but not runtime-verified. It does not merge the V1 legacy `store.db` and V2 `strategy_v2.db`, change their path semantics, or modify trading ledger schemas and execution behavior.


### P2 slice 3: migration Repository Protocols and SQLite Unit of Work

- Added application-owned Protocols for migration manifest, historical archive and research-definition repositories, plus a generic Unit of Work contract.
- Extracted the three V1 migration persistence repositories and the native migration inventory reader into infrastructure; old application import paths continue to re-export classes and exceptions for compatibility.
- Migration use cases accept injected repository ports. A static test now prevents application-layer SQLite connection creation.
- Added `SQLiteUnitOfWork` with validated DEFERRED/IMMEDIATE/EXCLUSIVE modes, one owned connection, commit-on-success and rollback-on-exception. Migration manifest, archive record/link/edge and research-definition writes now use this transaction boundary.
- Kept the historical archive additive-column migration under its own `BEGIN IMMEDIATE` lock and the DDL helper transaction, so concurrent schema initialization does not race the PRAGMA/ALTER check.
- Added tests for Unit-of-Work success, rollback, explicit rollback, misuse, repository Protocol conformance, immutable migration writes, concurrent repository initialization and DDL failure rollback.

Unit-of-Work scope is deliberately one physical SQLite database. The legacy `store.db` and V2 `strategy_v2.db` remain separate, and no cross-file transaction is claimed. Multi-repository transaction composition is not yet enabled in the existing order/ledger repositories; it requires dedicated failure-injection and balance-invariant coverage before adoption.


### P2 slice 4: market-data, provider and cache ownership

- Moved the canonical MACD/KDJ/RSI/ATR implementation to `backend/domains/market/indicators.py`; the old `stock_analysis.indicators` import is a module alias.
- Moved the content-addressed indicator LRU cache and optional Redis L2 cache to `backend/infrastructure/cache/`; the Redis HMAC key path remains repository-root `data_cache/cache_mac.key`.
- Moved the shared HTTP session/connection-pool/host-serialization transport to `backend/infrastructure/market_data/http_client.py`.
- Moved the source circuit breaker/token-bucket/recovery state to `backend/infrastructure/market_data/source_guard.py`; persisted state remains repository-root `data_cache/source_guard.json`.
- Moved Sina and Tencent implementations to `backend/infrastructure/market_data/providers/`, added an application-owned `MarketDataProvider` Protocol and a stable provider registry.
- Updated legacy `stock_analysis.data`, `stock_analysis.bonds` and `stock_analysis.store` to use canonical provider/cache infrastructure directly. Old module import paths remain aliases for compatibility.
- Added tests for old/new module identity, provider contract conformance, canonical package ownership and preservation of both runtime state paths.

The EastMoney provider and the large `stock_analysis.data` / `stock_analysis.bonds` orchestration modules have not yet been split. The provider fallback order and volume-unit conversions are unchanged. This is a source relocation and contract extraction, not a claim of live market-data parity; runtime tests and real-source comparisons remain pending.


### P2/P3 slice 5: cross-cutting infrastructure and market-data inventory

- Moved logging, performance sampling and local secret protection into `infrastructure/observability` and `infrastructure/security`, preserving legacy module identities.
- Preserved the repository-root logging path `data_cache/logs`.
- Added `backend/inventory/market_data.md` with canonical module ownership, runtime path invariants and remaining legacy responsibilities.
- `stock_analysis.data` and `stock_analysis.bonds` remain transitional orchestration modules. Their full split is deferred until EastMoney is represented by the same provider contract and the existing source fallback, retry, volume-unit and trading-session semantics have regression coverage.


### P3 slice 1: pure bond and strategy domain extraction

- Moved pure bond risk scoring and exchange/lot/tick/order quantity rules into `domains/bonds`.
- Split bond lifecycle policy evaluation into `domains/bonds/lifecycle.py` and the SQLite-backed evidence query into `application/queries/bond_lifecycle.py`.
- Moved V1 legacy strategy value objects into `domains/strategy/legacy_models.py`; kept the module explicitly named legacy pending V1/V2 contract parity work.
- Moved staged MACD sell policy and intraday decision rules into `domains/strategy`.
- Replaced the sell policy's private MACD formula with the canonical `domains/market/indicators.macd` calculation; retained the previous private return shape through a compatibility wrapper.
- Added tests for legacy module identity, domain import independence and canonical MACD reuse.
- Added `backend/inventory/legacy_stock_analysis.md` to classify the remaining 94-module legacy package by responsibility and migration order.

These are initial bounded-context extractions. Strategy V1/V2 contracts, full selection/runtime/backtest services and all old import shims remain in place pending parity and runtime evidence.


- Extended the canonical market MACD function with explicit EMA warm-up controls. The V1 staged sell policy and Strategy V2 completed-30m MACD adapter now share that implementation; the V2 native feature path retains an independent pandas golden-vector parity test. Incremental indicator caching keeps its optimized recurrence rather than introducing another public formula.


### P3 slice 2: one shared market indicator formula core

- Added pure sequence-based `domains/market/indicator_math.py` for EMA, MACD, RSI, KDJ, SMA and ATR, including pandas-compatible `adjust=False` EMA missing-value and warm-up semantics.
- Converted the pandas-facing `domains/market/indicators.py` into a thin DataFrame/Series adapter over that core.
- Refactored Strategy V2 `IndicatorService` to use the same core for MACD, KDJ, RSI, ATR, SMA and EMA, removing its parallel formula helpers.
- Kept the V1 staged-sell warm-up contract explicit through per-EMA `min_periods` arguments. The native 30-minute MACD feature adapter also uses the same formula.
- Advanced the V2 indicator implementation identifier to `v2-indicators-2` so new evidence snapshots distinguish the shared-core implementation; historical snapshot versions are unchanged.
- Added pandas-oracle tests covering EMA gaps/warm-up, MACD default and V1 warm-up, KDJ, RSI and ATR including partial OHLC gaps. Existing V2 indicator parity and 30-minute golden-vector tests remain in place.

This is a formula consolidation, not a strategy policy redesign. The incremental indicator cache retains its specialized append-only recurrence and still delegates full refreshes to the canonical market formula.


- Completed the schema-initialization audit for V2 review parity and external broker evidence: both now use the shared atomic DDL helper. Added rollback and concurrent-startup regression tests for both stores; external broker WAL mode remains unchanged.


## 12. Migration continuation checkpoint (2026-12-15)

Latest inspected main commit: `dd369d51a6b93c2e44ad8c4a2b1ffd4f78e5622b`.

### Feature-preservation guard added

- The static HTTP route inventory still enumerates 322 method/path pairs across 14 canonical router modules.
- Added a compatibility identity test for all 13 former `server.routers.*` modules and the former Strategy V2 router path. Each legacy import must resolve to the exact same Python module object as its canonical `api.v1.routers.*` implementation.
- The root launchers remain unchanged: `main_fastapi.py` inserts `backend/` before importing the canonical ASGI supervisor; `main.py` inserts `backend/` before importing the research/backtest CLI dependencies.
- No old package or router compatibility facade was deleted.

### SQLite transaction failure-path correction

- `SQLiteUnitOfWork` now explicitly rolls back if `commit()` raises while the transaction remains active, then re-raises the original commit error and closes its owned connection.
- Added deferred-foreign-key commit-failure tests for both path-owning and borrowed-connection Unit of Work implementations.
- Existing database identity and repository transaction boundaries are unchanged.

### Verification state

The workflow run for `dd369d51a6b93c2e44ad8c4a2b1ffd4f78e5622b` completed with failure, but the Backend tests and Frontend typecheck/build jobs expose no executed steps. The job-steps endpoint returns an empty step list. This is not test evidence and must not be described as a source-code test failure or a passing run.

The new compatibility, transaction and provider golden-vector tests are committed but unexecuted. No runtime route/OpenAPI comparison, Windows startup, full pytest, frontend build, safe-copy database fingerprint comparison, or V1/V2 ledger reconciliation is claimed. P2-1 through P2-4 and later P3-P5 migration gates remain open until their respective evidence is collected.


### Root duplicate package retirement (2026-12-15)

The root-level `server/` and `stock_analysis/` trees were verified against
their canonical `backend/server/` and `backend/stock_analysis/` counterparts:
all 72 root `server/` files and all 94 root `stock_analysis/` files had
matching canonical paths; none lacked a backend counterpart. The root copies
had drifted substantially and were not safe to retain as parallel
implementations.

The duplicate source/assets have now been removed from the repository root.
Two minimal root `__init__.py` compatibility packages remain. They add the canonical
`backend/` directory to `sys.path` when necessary, then redirect their package
search paths and `__file__` to the canonical backend packages,
so historical `import server.*` and `import stock_analysis.*` imports still
resolve to backend code. The root launchers and their runtime data paths are
unchanged.

A subprocess regression test deliberately imports from the repository root
with `PYTHONPATH` removed, then verifies that package files and representative
submodule specifications resolve into `backend/`. Existing route inventory
and legacy-router identity tests guard API behavior. This removes duplicate
implementations, not functionality; the compatibility test still requires
execution on the supported Windows and CI environments before this cleanup
can be accepted as runtime-verified.


### Provider golden-vector preservation gate (2026-12-15)

Added an offline cross-provider minute-bar golden-vector test for stock,
Shenzhen convertible-bond and index assets. It routes equivalent OHLCV values
through EastMoney, Sina and Tencent adapters and asserts identical timestamps,
OHLC values and canonical volume in lots (`手`). The Sina fixtures deliberately
use native source units so the test detects both missing and duplicate
conversion. Provider-specific parser/unit tests remain in place.

This adds source-contract evidence only; it has not executed while Actions
continues to allocate no runner steps. P2-1 remains open pending real test
execution, provider fallback/network evidence and copied-database persistence
verification.


## 13. P2-2 shared asset-history pagination (in progress; static change committed)

- Added `MarketKlineHistoryService` as the shared Application query contract for stock, convertible-bond and index daily/minute cursor pages.
- The service owns bounded reads, exclusive timestamp cursors, 1m/5m direct pages, 15m/30m/60m aggregation, weekly aggregation and `has_more` calculation. It never triggers provider network calls.
- Kept asset-specific synchronization/provider selection outside this query service:
  - Stock: existing EastMoney → Sina → Tencent fallback and the stock weekly cursor behavior remain in their existing use cases.
  - Convertible bond: keeps the legacy native 15m/30m/60m bars and overlays the resampled 5m bars, with the established 5,000-row source-window cap.
  - Index: uses the resampled 5m history without a native-period overlay, also retaining its 5,000-row source-window cap.
- Bond and index compatibility entrypoints now delegate page reads to the shared Application service. The V1 SQLite adapter continues to use the existing `daily_bar` and `minute_bar` tables and preserves legacy Store monkeypatch seams used by regression tests.
- Added Application service tests for asset routing, native-period overlay, weekly cursor policies and bounded source windows. Existing pagination tests continue to protect bond cursor ordering and native/resampled merge behavior.

**Verification:** the source and tests are committed, but not executed. The latest Actions job allocation still reports `runner_id=0` and empty steps. No pytest, frontend, Windows or SQLite runtime result is claimed. The shared pagination refactor is not accepted until these tests run on a real runner and the API/K-line cursor behavior is compared against the existing UI calls.


## 14. P2-3/P2-4 persistence convergence and DDL recovery (in progress)

### Store responsibility audit

- The current `backend/stock_analysis/store.py` is now a compatibility/application facade over Infrastructure repositories and Application services. A source scan found no direct `.execute(`, `.executemany(`, `pd.read_sql`, or `sqlite3.connect` calls in that module.
- V1 connection/bootstrap ownership is in `infrastructure/persistence/sqlite/v1_database.py`; market bars, universe, bond profiles, snapshots, ticks, sync state, strategy versions and pool records are delegated to dedicated V1 repositories.
- Remaining facade responsibilities include legacy public names, repository/service singleton construction, trading-calendar process state and cross-module compatibility. Those are still candidates for further extraction; the facade is not retired.
- V2 remains a physically separate database selected by `STRATEGY_V2_DB_PATH`; no schema or file consolidation is allowed.

### DDL atomicity and recovery

- V1 base table/index/trigger creation and additive compatibility-column migrations now run in the same `execute_schema_transaction(..., migration=_apply_additive_migrations)` transaction.
- An injected interruption during additive migration must roll back both the partially applied `ALTER TABLE` operations and new base-schema objects. The existing recovery test now checks that the base `universe` table is absent after the failed bootstrap and that the next cold bootstrap completes the schema.
- V1 thread and process cold-start concurrency tests remain in place. V2 strategy/account/suite repositories continue to use the shared atomic DDL helper.
- Added a dual-database safe-copy regression test: it creates independent V1/V2 files, backs each up with SQLite's online backup API, runs integrity checks, compares row counts, and verifies neither copy contains the other database's tables.

**Verification boundary:** these are committed tests and static source checks only. They do not constitute a backup of the user's actual production `store.db` and `strategy_v2.db`. Real safe copies, schema fingerprints, critical-table row counts, WAL integrity and V1/V2 history reconciliation remain pending until the actual runtime files are available and a real test runner executes.


## 15. Local Windows verification fallback

GitHub-hosted Ubuntu and Windows jobs continue to fail before runner assignment, even though the GitHub Status dashboard currently reports Actions operational. Added `scripts/verify_migration_windows.ps1` as a reproducible local evidence path.

Run from PowerShell at the repository root:

```powershell
.\scripts\verify_migration_windows.ps1
```

The script records the current commit and tool versions, performs an ASGI import/app-construction smoke check, runs the full pytest suite, installs the locked frontend dependencies, and runs the frontend production build. Each command gets a separate log and exit code under `artifacts/verification/windows-<timestamp>/`. It exits nonzero if any required command fails. Use `-SkipFrontendInstall` only when the matching lockfile dependencies are already installed.

This script is not a replacement for GitHub Actions. No local Windows execution has been performed by this assistant; the first real run still needs to be executed on the Windows workstation and its logs reviewed.


## 16. P3 bond history extraction (in progress)

- Added `BondDailyHistoryService` to Application. It owns bounded initial/incremental daily synchronization, EastMoney → Sina → Tencent exception fallback, local cooldown checks, persistence and `has_more` calculation.
- `fetch_bond_daily_page` remains as the legacy entrypoint but delegates to the Application service through `V1DailyBarRepositoryAdapter`.
- The adapter accepts optional Store call-through functions so existing compatibility/test seams remain intact while the actual SQL remains in Infrastructure.
- Added unit tests for primary-provider success, EastMoney → Sina fallback, Sina → Tencent fallback, empty-primary behavior, and same-day cooldown.
- The shared `MarketKlineHistoryService` from P2-2 now handles cursor reads for stock/bond/index; the bond service handles only the initial/incremental sync use case. Provider-specific behavior remains injected.

**Migration boundary:** the full legacy `fetch_bond_daily` path, bond profile/lifecycle/event sync, sector/industry enrichment, and all V1 strategy/selection/combination/execution/review semantics are not yet fully extracted or parity-accepted. The new tests have not executed because the CI jobs still fail before runner assignment.


## 17. P4 V1 strategy inventory pagination (in progress)

- The read-only V1 migration audit's `fusion_strategy_version` scan previously used `LIMIT/OFFSET` while its docstring claimed keyset pagination.
- Replaced offset paging with a composite key cursor `(strategy_id, version)`, preserving deterministic ordering and scanning beyond the former 2,000-row concern without repeatedly skipping earlier rows.
- Added a 1,301-record regression fixture spanning 13 strategy IDs, page size 127, duplicate-key protection and an invalid-JSON record check.

**Migration acceptance remains blocked:** this improves source inventory completeness/performance only. It does not establish semantic parity. Fusion versions, paper presets, six strategy-set families, Strategy Lab trade/event definitions, archived history, combination bindings, execution and review still require complete manifest reconciliation and same-data V1/V2 comparison. All new tests remain unexecuted while Actions cannot allocate runners.


## 18. Index daily history and migration digest reconciliation

- Added `IndexDailyHistoryService` in Application and changed the legacy `_index_daily_page` entrypoint to delegate to it. It retains the existing EastMoney-only bounded sync, initial five-year window, ten-day incremental overlap, local-only fallback on provider exceptions, and exclusive cursor read.
- Added unit tests for initial sync, provider failure/local fallback, current snapshot no-fetch behavior, and exclusive cursor semantics.
- The migration batch now compares each V1 source family's current digest with its exact manifest digest. Missing manifests and stale/different digests are separately reported.
- Historical archive reconciliation now checks each source row's digest as well as manifest presence; a present-but-stale archive manifest can no longer count as accounted.

The latest inspected Actions runs for commit `f39c76bc0f46c567d2ac2621a54b1e598361e205` (`49465219389` CI and `49465219434` Windows compatibility) still failed before runner assignment: all three jobs had `runner_id=0`, blank runner names and empty steps. The new index and migration reconciliation tests are therefore not yet executed.


## 19. Convertible-bond minute history extraction

- Moved the V1 bond-minute fallback use case into `BondMinuteHistoryService` in Application.
- Preserved the exact provider order: EastMoney push2his → AKShare EastMoney compatibility endpoint (unless EastMoney circuit-breaker/unavailable state says not to retry the same provider family) → Sina → Tencent.
- Preserved source-specific OHLC/volume/date-window validation before accepting a provider response, the per-bar volume provenance metadata, the old period allowlist, and the existing local accumulation/page-limit behavior.
- Kept `fetch_bond_minute` as the public compatibility entrypoint. Its injected legacy seams are resolved at call time so monkeypatched adapters and existing integrations remain observable.
- Added service tests for primary success, full fallback order, circuit-breaker behavior, source metadata and unsupported periods.

The latest Actions result before this extraction still had runner allocation failures; the new service and regression tests are not yet runtime-verified. No existing endpoint or public legacy entrypoint has been removed.


## 20. Sector/industry archive and market history extraction

- Added `application/services/sector_market_data.py` as the Application owner for industry-to-board history orchestration.
- `fetch_sector_daily` and `fetch_sector_minute` remain compatibility entrypoints in `stock_analysis.bonds`; they delegate to the service.
- Preserved sector normalization through the existing domain matcher and cached EastMoney board map, the `90.BKxxxx` secid convention, 1-minute trend endpoint, other-period K-line endpoint, SQLite asset key `sector`, daily incremental cursor, once-per-day fetch marker, and stale-local-data fallback on incremental daily failures.
- Existing bond profile, stock-industry mapping and bond-to-stock mapping paths are already routed through Application services and Infrastructure repositories/providers. The legacy `bonds.py` functions remain wrappers; further cleanup is blocked on import and behavioral parity gates.

## 21. V1 strategy-source and historical-link reconciliation

The current read-only inventory enumerates these independent V1 definition sources:
- Saved StrategySet versions from `rs_strategy_version` / `strategy_set_store`.
- Built-in StrategySet presets from `strategy_set_presets.PRESETS`.
- Immutable fusion versions from `fusion_strategy_version`.
- Paper strategy presets from `paper_strategy_presets.PRESETS`.
- Strategy Lab research definitions from `strategy_lab.STRATEGIES`, retaining the separate `trade` and `event` research kinds.

The history inventory covers `rs_strategy_version`, `rs_run_config`, `rs_event`, `rs_trade`, `rs_fill`, `rs_position`, `rs_order`, `rs_account`, `rs_backtest`, `rs_review`, `rs_iteration` and `selection_snapshot`. It records schema, primary keys, source digests and explicit strategy/version references found in structured JSON fields. V2-generated selection tables are reported separately and are not counted as V1 source assets.

The migration batch now reports explicit historical binding totals by source table: linked references, unresolved source-version references and intentionally unbound archived records. An unresolved version is not hidden by a successful raw-history archive write. Source digests are reconciled against each manifest row. This is still an inventory/reconciliation gate, not a migration-completion claim: excluded definitions, unresolved historical links and semantic differences must be reviewed before acceptance.

## 22. V1 Store responsibility convergence

- V1 SQLite connection ownership remains in `infrastructure.persistence.sqlite.v1_database`; `stock_analysis.store._conn/connect` are compatibility entrypoints and continue to resolve the current `DB_PATH` dynamically.
- TTL cache implementation remains in `infrastructure.cache.local_ttl`; the legacy module re-exports its names for existing callers.
- Concrete V1 Repository construction is now centralized in `infrastructure.persistence.v1_repository_factory.V1RepositoryFactory`. The facade retains lazy singleton getters and the path-sensitive store-status repository cache to preserve database-switching behavior and test injection seams.
- Pure exchange-session policy remains in `domains.market.trading_calendar`; provider loading/fallback orchestration is delegated to `application.services.trading_calendar_loader`. Store-level state names and the public refresh entrypoint remain compatible.

**Verification status for these latest slices:** new tests have been added for sector market history, historical strategy-version links and calendar loading. They have not run. The Actions runs for the latest push still terminate before any runner starts (`runner_id=0`, blank runner name, empty steps); therefore they provide no pytest, frontend build or Windows runtime evidence. No compatibility package or legacy facade has been deleted.


## 23. Seven-domain V1/V2 parity matrix

A shared harness now exists at `backend/strategy_v2/application/strategy_domain_parity.py`. It runs V1 and V2 adapters on isolated deep copies of the same frozen input, hashes the normalized input, reports field-level output differences and refuses to accept a matrix when any domain is missing, diverged or errors. It defines seven mandatory domains:

| Domain | V1 oracle/source | V2 target | Current evidence |
|---|---|---|---|
| 选债 | `strategy_selection`, `strategy_fusion`, `strategy_set_rules.select_pool` | `native_selection_features`, `selection_scoring.rank_candidates` | Same-input feature parity test added against `build_decision_frame`; runtime result pending. |
| 买入 | `strategy_set_rules.rule_signals`, `paper_strategy_runtime`, `strategy_set_engine.Session` | `strategy_contracts`, shared decision/execution runtime | Real same-input comparison pending. |
| 卖出 | `strategy_sell_policy`, `strategy_set_rules`, `strategy_set_engine.Session` | `strategy_contracts`, `execution_model` | Dedicated V2 sell-state parity still unproven. |
| 风控 | `bond_risk`, `paper_execution.calculate_risk_limited_target_quantity`, V1 run lifecycle | `risk_policy.evaluate_risk_policy`, `RiskReviewService` | Real same-input comparison pending. |
| 组合 | `strategy_combo_adapter.compile_four_part_combination`, `strategy_set_store` | V2 suite repository and version-bound dependencies | Version-binding parity pending. |
| 执行 | `paper_execution`, `strategy_set_engine.Session`, V1 run execution/ledger | `NextBarExecutionModel`, `BacktestRunner` | Real same-input fill/fee/partial-fill/restart comparison pending. |
| 复盘 | `strategy_set_review`, V1 paper/replay parity | `review_calculators`, `ReviewParityRunner` | A dedicated review parity runner exists; representative same-data runs remain unexecuted. |

The harness itself is infrastructure for parity tests, not evidence that the seven domains already match. The only domain with a dedicated V1/V2 runner is review; the other six still require explicit adapters and representative frozen datasets. Do not set any domain to parity until its runner produces a same-input report with no unexplained differences.


Selection parity has progressed beyond a mapping-only inventory: `tests/strategy_v2/test_native_selection_features.py` now feeds the same frozen 5-minute bond history and point-in-time timestamp into the V1 decision-frame oracle and V2 native feature adapter through the shared harness. It compares `sel_amount5`, `sel_above_ratio` and `sel_hist_days`, and records the canonical input fingerprint. This is a focused feature-level comparison, not yet a full candidate-universe/top-10 ranking parity result.
