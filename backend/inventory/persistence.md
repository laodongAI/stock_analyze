# Persistence and database ownership inventory

> Snapshot: 2026-12-14, branch `main`
> Scope: static source inspection of the primary legacy and Strategy V2 persistence modules.
> This is an ownership inventory, not a generated live-database schema dump. Exact column/index/trigger parity still requires a copy of the user's runtime databases.

## 1. Database files and connection ownership

| Logical store | Default path / service | Current owners | Transaction / connection notes |
|---|---|---|---|
| Legacy operational and market store | Repository-root `data_cache/store.db` | `infrastructure.persistence.sqlite.v1_database` plus V1 repositories; `stock_analysis.store` remains the compatibility facade and schema/calendar owner | Thread-local SQLite connection, WAL, 30s connect timeout, migration lock and existing transaction scopes; V1 repositories share the same `store._conn()` factory. |
| Strategy V2 store | `STRATEGY_V2_DB_PATH`, default relative path `data_cache/strategy_v2.db` | V2 strategy, suite, backtest job/run/report, paper account, review, parity, monitor-pool and external broker repositories | Repositories use the shared SQLite connection factory and stable database target; each retains its own schema initialization and explicit transaction policy. Busy timeout and foreign-key PRAGMA remain repository-specific. |
| MongoDB archive | `SA_MONGO_HOST` / `SA_MONGO_PORT`, DB `stock_analysis` | `stock_analysis.docstore` | Optional best-effort archive for alerts, scan snapshots and audit logs. Mongo failure is designed not to block the main workflow. |
| Redis cache | `127.0.0.1:6379` defaults, configurable through cache settings | `stock_analysis.cache` and ops health/supervisor | Optional cache layer; connection lifecycle and fallback currently live in the legacy cache module. |

Important path distinction:
- `store.DB_PATH` is derived from the source file location and resolves to repository-root `data_cache/store.db`.
- V2 repositories default to a relative path. Their effective location therefore depends on process working directory unless `STRATEGY_V2_DB_PATH` is explicitly set.
- Do not change either path, merge the files, or move either database as part of package migration.

## 2. Legacy `store.db` table ownership observed

### Core market, universe and selection tables (legacy V1 schema; access is being split)

`universe`, `bond_profile`, `bond_profile_history`, `bond_profile_event_history`, `universe_snapshot`, `backtest_universe_pool`, `backtest_universe_pool_snapshot`, `daily_bar`, `minute_bar`, `fetch_log`, `snapshot`, `selection_snapshot`, `market_tick`, `sync_state`, `fusion_strategy_version`.

The store performs in-place additive migrations for:
- `market_tick`: `trading_status`, `market_phase`, `best_bid`, `best_ask`.
- `minute_bar`: `volume_source`, `volume_unit`, `volume_mode`, `volume_period`.
- `backtest_universe_pool_snapshot`: `filters_json`, `metrics_json`.

### Legacy strategy/run tables

`stock_analysis.strategy_repository`:
- `strategy_definition`
- `strategy_definition_version`
- `strategy_lifecycle_event`
- `strategy_validation_evidence`
- `strategy_run_instance`
- `strategy_run_account`

`stock_analysis.strategy_set_store`:
- `rs_strategy_version`
- `rs_run_config`
- `rs_event`
- `rs_trade`
- `rs_fill`
- `rs_position`
- `rs_order`
- `rs_account`
- `rs_backtest`
- `rs_review`
- `rs_iteration`

### Additional operational tables observed in modules using the legacy store

- EastMoney OCR/sync: `em_position`, `em_account`, `em_order`, `em_deal`, `em_sync_log`, `gui_audit`.
- Announcement evidence: `bond_announcements`, `bond_announcement_sync_state`.
- Operations audit: `ops_audit`.
- CB event collection writes point-in-time evidence to `bond_profile_event_history`.

The list above is not yet a complete dump of every lazily-created table in every legacy module. P0 still requires a runtime schema snapshot from a copy of `store.db`.

## 3. Strategy V2 `strategy_v2.db` table ownership observed

| Repository | Tables |
|---|---|
| `strategy_repository.py` | `strategy_assets`, `strategy_versions` |
| `suite_repository.py` | `strategy_suites`, `strategy_suite_versions`, `suite_risk_reports`, `suite_approvals`, `suite_snapshots`, `suite_research_snapshots`, `suite_audit_events` |
| `backtest_job_repository.py` | `strategy_backtest_jobs`, `strategy_backtest_job_events` |
| `backtest_run_repository.py` | `strategy_backtest_runs`, `strategy_backtest_run_events`, `strategy_backtest_decision_evidence` |
| `backtest_report_repository.py` | `strategy_backtest_reports` |
| `paper_account_repository.py` | `paper_accounts`, `paper_positions`, `paper_orders`, `paper_fills`, `paper_ledger_events` |
| `review_report_repository.py` | `strategy_v2_review_reports` |
| `review_parity_repository.py` | `strategy_review_parity_reports`, `strategy_review_parity_assessments` |
| `monitor_pool_repository.py` | `strategy_monitor_pool_snapshots`, `strategy_monitor_pool_members`, `strategy_monitor_pool_transitions` |
| `external_broker_evidence_repository.py` | `external_broker_order_mappings`, `external_broker_fills` |

V2 repository schema initialization now uses the shared `execute_schema_transaction` helper, including the review-parity and external-broker repositories that were previously separate exceptions. The helper executes complete DDL statements inside one `BEGIN IMMEDIATE` transaction and rolls back late DDL/trigger/index failures. The paper-account and strategy repositories retain their migration callbacks inside that same atomic boundary.

## 4. P2 risks to resolve before unifying persistence

1. **Connection lifecycle versus connection policy:** all inspected legacy/V2 SQLite access now uses one shared connection factory, while the legacy store retains its thread-local connection and V2 repositories retain per-operation connections. Do not introduce pooling or shared connections without concurrency and transaction evidence.
2. **Relative V2 database path:** default path is cwd-dependent, unlike the absolute legacy path.
3. **Split logical records:** legacy strategy definitions/runs, strategy-set `rs_*` records, V2 immutable assets/suites/runs and V2 paper accounts coexist. They must not be collapsed based on similar names; version binding and ledger semantics differ.
4. **Migration ownership is distributed:** DDL and additive ALTER statements are executed from repository/module initialization. A migration registry/version table and single migration runner are needed before schema evolution is centralized.
5. **Read-only adapter contract:** V1 preflight and point-in-time data adapters use the shared factory with SQLite read-only URI mode and `query_only`; an explicit read-only application port remains a later extraction.
6. **Mongo/Redis are optional:** preserve current best-effort semantics; neither may become a mandatory dependency for core market, order, ledger or strategy workflows.

## 5. Required evidence before P2 completion

- Capture `sqlite_master` plus `PRAGMA table_info`, `index_list`, `foreign_key_list` and trigger definitions from a safe copy of both DB files.
- Record schema fingerprints and row counts for all business-critical tables before/after migration.
- Verify WAL mode, foreign-key behavior, busy timeout, concurrent writes and rollback semantics.
- Verify that all old and new repository adapters address the same intended DB file.
- Run ledger invariants, strategy version/snapshot binding checks and V1/V2 parity checks against copied production-like data.
- Keep a reversible backup and never auto-migrate a user's live database during package relocation.


## 6. Read-only runtime audit utility

Use `python scripts/audit_backend_persistence.py` from the repository root to capture the current schema of both configured database files. The script opens source DBs in SQLite read-only/query-only mode and writes only the report JSON under `data_cache/reports/`. Use `--no-row-counts` when a fast schema-only snapshot is preferred. Keep the resulting report with the migration evidence; do not attach a live DB or run migrations as part of this audit.


## 7. P2 source extraction: shared SQLite primitives

The following source changes are now committed:

- `backend/infrastructure/persistence/sqlite/connection.py` is the shared connection factory. It centralizes connection creation and optional row factory, timeout, busy timeout, foreign-key and query-only settings. It intentionally does not resolve paths, create directories, select journal mode, initialize schemas, or start transactions.
- `backend/infrastructure/persistence/sqlite/transactions.py` owns the atomic DDL-script transaction helper. The old `backend/strategy_v2/infrastructure/sqlite_schema.py` path is a compatibility alias.
- Ten Strategy V2 repositories use the shared factory while preserving their existing connection policy: strategy assets, suites, backtest jobs/runs/reports, paper accounts, review reports/parity, monitor pools and external broker evidence.
- Six V1 read-only Strategy V2 adapters use the same factory with `mode=ro` and `query_only=ON`: backtest preflight/context, bond features, EastMoney deals, execution constraints and market data.

The V1 migration manifest, immutable historical archive, Strategy Lab research-definition store and native migration inventory reader now live in `backend/strategy_v2/infrastructure/v1_migration_repository.py`. Application-owned Protocols are defined in `backend/strategy_v2/application/ports/migration_repositories.py`; the migration use cases accept injected manifest/archive/research repository implementations. The old application module import names remain available as compatibility re-exports for existing callers.

- The legacy `stock_analysis.store` thread-local connection now uses the shared factory with its original 30-second timeout, 30-second busy timeout, tuple row behavior and WAL initialization. The trading backup connection also uses the shared factory.
- A static regression test checks that legacy `stock_analysis` and Strategy V2 infrastructure modules do not open independent SQLite connections directly.

No database file path, schema, transaction boundary, connection lifetime, row shape or trading ledger behavior was intentionally changed by this extraction. The V2 default path remains working-directory-relative and is deliberately not normalized yet because that could select a different existing database when launched from a different directory.

These changes are **source committed but not runtime-verified** until the new SQLite tests, complete pytest suite, Windows startup and copied-database schema/ledger checks run successfully.


### Strategy V2 database path policy

`backend/infrastructure/persistence/sqlite/paths.py` now owns the default V2 path selection for the nine repositories that share the strategy database. It preserves the exact existing selection rule: explicit constructor path first, otherwise `STRATEGY_V2_DB_PATH`, otherwise the literal relative path `data_cache/strategy_v2.db`. It deliberately does not call `resolve()`, anchor the path to the repository root, or create directories. Repositories that support `:memory:` now use an isolated shared-cache database target with an anchor connection; the persistent backtest-job queue continues to reject `:memory:`. The explicit-path external broker evidence repository remains separately configured.

A regression test covers explicit path precedence, environment override, the unchanged relative default and `:memory:`. This centralizes duplicated configuration without silently redirecting an existing user's database.


## 8. Transaction and schema-initialization policy inventory

The connection factory consolidation intentionally did not normalize transaction behavior. The inspected implementations currently differ:

| Persistence component | Connection mode | Schema initialization / migration boundary | Write boundary |
|---|---|---|---|
| Legacy `stock_analysis.store` | SQLite default implicit transaction mode; thread-local; WAL | Atomic `execute_schema_transaction` under process schema lock; additive column migration guarded by a separate `BEGIN IMMEDIATE` | Existing store methods own their current commit/transaction scopes |
| V2 strategy assets/versions | `isolation_level=None` | Shared `execute_schema_transaction` with guarded additive migration callback | Explicit `BEGIN IMMEDIATE` |
| V2 suites | `isolation_level=None` | Shared `execute_schema_transaction` | Explicit `BEGIN IMMEDIATE` |
| V2 backtest jobs/runs/reports | `isolation_level=None` | Shared `execute_schema_transaction` | Explicit `BEGIN IMMEDIATE` for state transitions/claims |
| V2 paper accounts | `isolation_level=None` | Shared `execute_schema_transaction` with custom additive-column migration callback | Explicit `BEGIN IMMEDIATE`; ledger and order invariants remain repository-owned |
| V2 review reports | `isolation_level=None` | Shared `execute_schema_transaction` | Explicit `BEGIN IMMEDIATE` |
| V2 review parity | `isolation_level=None` | Shared `execute_schema_transaction` | Explicit `BEGIN IMMEDIATE` for immutable report/assessment writes |
| V2 monitor pools | `isolation_level=None` | Shared `execute_schema_transaction` | Explicit `BEGIN IMMEDIATE` |
| External broker evidence | SQLite default implicit transaction mode | Shared `execute_schema_transaction`; WAL mode remains enabled before DDL | Explicit `BEGIN IMMEDIATE` for evidence writes |
| V1 migration manifest | SQLite default implicit transaction mode | Shared atomic DDL transaction helper | Explicit `BEGIN IMMEDIATE` for digest-guarded idempotent upsert |
| V1 historical archive | SQLite default implicit transaction mode | Shared atomic DDL transaction plus separately guarded additive-column migration | Explicit `BEGIN IMMEDIATE` for immutable record/link writes; single-statement idempotent edge writes |
| V1 research definitions | SQLite default implicit transaction mode | Shared atomic DDL transaction including immutable triggers | Explicit `BEGIN IMMEDIATE` for immutable upsert |
| V1 data/preflight adapters | Read-only URI plus `query_only` | No schema initialization | Read-only queries only |

The differences are not automatically defects: some are deliberate (e.g. per-operation autocommit for V2 state machines, thread-local legacy store, immutable migration evidence). The remaining transaction audit is now about behavior rather than bulk DDL conversion: test process interruption between V1 base DDL and additive migration, concurrent initialization, trigger creation, busy timeout, per-operation rollback and ledger invariants against disposable copies. Do not normalize repository transaction scopes solely for stylistic consistency.


## 9. V1 migration persistence extraction and transaction hardening

The following migration persistence classes have been extracted from application workflow modules into `backend/strategy_v2/infrastructure/v1_migration_repository.py`:

- `MigrationManifest`: digest-guarded source-to-target migration ledger.
- `HistoricalArchiveRepository`: append-only V1 raw history, strategy-version links and relational edges.
- `ResearchDefinitionRepository`: immutable research-only definitions; no executable strategy asset or order permission is created.
- `audit_native_migration_database`: read-only native V2/migration inventory query adapter.

Application-owned contracts live in `backend/strategy_v2/application/ports/migration_repositories.py`. Migration workflows now accept the relevant Protocol implementations for manifest, archive and research-definition persistence. Existing application import paths continue to expose the repository classes/exceptions for compatibility.

Schema initialization for these three repositories now uses `execute_schema_transaction`, including the historical archive's immutability triggers and research-definition triggers. The historical archive's additive `source_family` / `source_digest` column migration is separately protected by `BEGIN IMMEDIATE` after the base DDL transaction. This keeps concurrent initializers from racing the PRAGMA-check/ALTER sequence. Existing immutable triggers and table names are unchanged.

New tests cover digest conflicts, idempotent writes, immutable trigger behavior, archive edges, research-only status, Protocol conformance, concurrent initialization and DDL rollback when an incompatible pre-existing object makes schema creation fail.

These are source-level changes only until pytest executes on a real runner and the same checks are run against disposable copies of the user's two SQLite databases.


The V1 migration workflow reads the legacy `store.db` and writes the V2 `strategy_v2.db`. These are separate database identities. A SQLite Unit of Work cannot make a transaction atomic across both files; migration resumability therefore continues to rely on immutable source digests, idempotent target writes and the durable migration manifest. No ATTACH-based cross-database transaction or database merge is introduced.


The two schema initialization exceptions identified in the first audit have now been corrected: V2 review parity and external broker evidence DDL both use the shared atomic schema helper. Regression tests cover rollback after a late trigger/index failure and concurrent initialization for both repositories. This removes the previously documented unprotected `executescript` paths without changing their table definitions or WAL settings.



## 8. P2 transaction-boundary audit and shared application port

The application-wide transaction contract is now owned by
`backend/application/ports/unit_of_work.py`. The former
`backend/strategy_v2/application/ports/unit_of_work.py` path is a module-identity
compatibility alias; it no longer defines a second Protocol. The concrete
`SQLiteUnitOfWork` remains in `infrastructure/persistence/sqlite/unit_of_work.py`
and owns one connection to one database file.

Static transaction review of the current Strategy V2 repositories found that
write methods continue to open their own connections and start local
`BEGIN IMMEDIATE` transactions. This is intentional for now:

- Paper-account order/fill/ledger operations contain multi-table invariants and
  idempotency checks that must remain inside their existing local transaction.
- Backtest-run transitions atomically update the run projection and append its
  lifecycle event; decision evidence is separately append-only.
- Suite writes validate immutable version bindings and append audit/snapshot
  records within the suite repository's transaction.
- Backtest-job claims serialize worker ownership with `BEGIN IMMEDIATE`.
- Review, monitor-pool and external-broker evidence repositories retain their
  own database-local write boundaries.
- V1 `strategy_run_ledger` and V1 strategy-set storage remain on the legacy
  `store.db`; they are not transactionally coupled to V2 `strategy_v2.db`.

The audit did not find evidence that these repository operations should be
combined into one transaction merely because they belong to one user workflow.
Cross-repository Unit-of-Work injection is therefore deferred until a concrete
same-database use case is identified and has failure-injection, concurrency,
idempotency and ledger-balance tests.

Added regression coverage for the shared Protocol's canonical import identity,
runtime conformance of `SQLiteUnitOfWork`, and rollback of DDL plus data writes
when a Unit-of-Work scope raises.

**Verification status:** source and regression tests are committed but have
not been executed in this environment. The last confirmed GitHub Actions evidence is run
`49340168304` for commit `1bce2ec46a8ebfca7ce3fbf10d8bd864e7fa8741`;
both jobs completed before runner allocation with `runner_id=0` and zero
steps. Source commits after that run remain unverified. This static audit does not substitute for running the tests or
capturing schema fingerprints from safe copies of both configured databases.


## 10. P2-3 repository/cache split: current static audit and first extraction

### Legacy V1 store ownership

At the start of P2-3, `stock_analysis.store` combined four distinct responsibilities: SQLite connection/schema lifecycle, L1 TTL/single-flight cache, market persistence, and selection/backtest-pool/fusion-strategy persistence. The current split status is listed below; this baseline description is retained to explain the extraction sequence.

The core V1 schema created by its `_conn()` currently includes:
`universe`, `bond_profile`, `bond_profile_history`,
`bond_profile_event_history`, `universe_snapshot`,
`backtest_universe_pool`, `backtest_universe_pool_snapshot`,
`daily_bar`, `minute_bar`, `fetch_log`, `snapshot`,
`selection_snapshot`, `market_tick`, `sync_state`, and
`fusion_strategy_version`. Additive migrations currently cover market-tick
status/phase/bid/ask fields, minute-bar volume provenance fields, and dynamic
backtest-pool snapshot filter/metrics JSON.

### V2 repository transaction ownership

The current Strategy V2 repository set owns 29 tables across strategy assets,
suite/risk/approval/snapshot, backtest job/run/event/evidence/report, paper
account/order/fill/ledger, review/parity, monitor-pool and external-broker
evidence. All repositories resolve the same configured V2 database path through
`strategy_v2_database_path`, but each repository still owns its connection
lifecycle and local write transaction.

The inspected write boundaries use `BEGIN IMMEDIATE` for paper account
order/fill/ledger invariants, backtest run state/event writes, suite version and
approval writes, strategy version writes, job claim/state transitions, review
reports, parity assessments, monitor-pool snapshots/transitions, and external
broker evidence. These boundaries are intentionally retained. No evidence from
this static review justifies combining separate repository operations into one
larger transaction.

### First P2-3 source extraction

The process-local TTL/single-flight implementation has moved to
`infrastructure/cache/local_ttl.py`. It continues to use the existing Redis
adapter as L2 and preserves the L1 key/value timestamp structure, lock behavior,
single-flight gate, wait timeout, force-refresh semantics and TTL write-through.
`stock_analysis.store` now exposes compatibility aliases to the exact same
functions and state objects; it no longer contains a second TTL implementation.

### Remaining P2-3 work and explicit risks

- Keep `stock_analysis.store` as a temporary compatibility facade while
  deciding whether calendar refresh state, WAL checkpoint and status-cache
  orchestration need dedicated Application/Infrastructure owners.
- Repository ports now cover minute bars, daily bars, stock bars, universe,
  bond profiles, and dynamic backtest pools. V1 static/dynamic pool, sync-state,
  fusion-version, snapshot and bond-query SQL are delegated to Infrastructure.
- A real V1 Unit of Work is used by dynamic-pool evaluation/snapshot capture;
  V1-to-V2 migration evidence writes also use a single-database Unit of Work.
  Most V2 repositories still own their explicit per-operation transactions.
  Further UoW injection must be driven by a concrete same-file multi-repository
  use case; never claim atomicity across V1 and V2 files.
- V1 base DDL now runs through `execute_schema_transaction`; additive column
  compatibility migrations run in a separate `BEGIN IMMEDIATE` transaction.
  The two phases remain separate because `PRAGMA journal_mode=WAL` is outside
  a transaction. Failure injection, thread/multiprocess cold-start and
  fingerprint-reopen tests are committed.
- V2 schema creation uses the shared atomic DDL helper, with paper-account
  additive migration inside its schema transaction. Concurrent initialization,
  rollback and schema-reopen tests cover the major repositories.
- No live database schema fingerprint or row-count evidence has been captured
  from safe copies of the user's two configured DB files. They must remain
  separate and must not be modified during the audit.

**Verification status:** source and offline regression tests are committed;
GitHub Actions still terminates both jobs with `runner_id=0` and zero steps.
No pytest, Ruff, Windows startup or live/copy database migration pass is claimed.

### Second P2-3 source extraction: V1 database connection owner

The thread-local V1 `store.db` connection and its existing base-schema /
additive-migration bootstrap now live in
`infrastructure/persistence/sqlite/v1_database.py`. The legacy
`stock_analysis.store._conn()` and `connect()` remain compatibility entry
points and pass the unchanged `store.DB_PATH` into the Infrastructure adapter.
The thread-local object and schema lock are shared by identity, not duplicated.

Preserved source-level settings:
- same repository-root `data_cache/store.db` path derivation in the legacy facade;
- 30-second SQLite timeout and 30-second busy timeout;
- tuple row behavior (`row_factory=None`);
- WAL initialization;
- same base DDL and same additive ALTER migration sequence;
- same thread-local connection lifetime and explicit close-on-migration-error.

The base DDL still uses the original `executescript` behavior and additive
migrations remain in their own `BEGIN IMMEDIATE` transaction. This extraction
does not claim to make base DDL atomic or change migration semantics. Regression
coverage asserts the legacy facade delegates to the single Infrastructure
connection owner and retains the shared thread-local and lock identities.

### Third P2-3 source extraction: V1 market-bar repository

Daily and minute bar persistence has moved to
`infrastructure/persistence/repositories/v1_market_bars.py`. The repository
owns SQL for `daily_bar` and `minute_bar`: daily/minute upserts, full reads,
keyset page reads, volume provenance columns and date normalization.
`stock_analysis.store` keeps its existing timed public functions as a facade
and lazily binds the repository to the single V1 connection owner.

No table, primary key, SQL ordering, page boundary, row shape, volume metadata
field, connection lifetime or transaction scope was intentionally changed.
Offline SQLite round-trip coverage exercises daily/minute writes, page reads and
volume provenance. This does not yet split bond-profile, selection-snapshot,
market-tick, dynamic-pool or legacy-fusion repositories.

## 11. Current P2 execution status (updated 2026-12-14)

- P2-1: EastMoney adapter and three-provider registry are committed. Contract
  and parser tests exist; live EastMoney/Sina/Tencent parity, real network
  fallback and latency/failure checks remain pending.
- P2-2: provider wire adapters, AkShare daily/calendar adapters, bounded retry,
  daily history fallback, stock daily synchronization, cursor-based stock
  history pagination, minute synchronization, bar scheduling/aggregation and
  OHLCV normalization are separated. `stock_analysis.data` is now primarily a
  compatibility facade. Its legacy full-history K-line entry point remains for
  callers that have not moved to bounded page/tail APIs.
- P2-3: V1 SQL has been extracted from `stock_analysis.store` into dedicated
  Infrastructure repositories; the facade no longer owns application SQL
  queries. Application ports now cover minute bars, stock bars, daily bars,
  universe persistence and dynamic backtest pools. Dynamic pool close capture
  is the first V1 workflow using a real `SQLiteUnitOfWork` connection shared
  by its read and snapshot write. Calendar policy is in Market Domain and
  AkShare access in Infrastructure. `store.py` remains for compatibility,
  calendar refresh state, WAL checkpointing and status-cache orchestration.
- P2-4: in progress. V1 base DDL now uses atomic schema execution; additive
  compatibility migrations remain serialized with `BEGIN IMMEDIATE`. V1 cold
  reopen fingerprint parity, thread-level and spawn-based process-level cold
  initialization, and connection cleanup on bootstrap failure have regression
  tests. V2 strategy/suite/paper-account schema reopen parity is also covered.
  A read-only schema fingerprint/row-count audit utility and dual-file isolation
  test are in place. Real safe copies of both user databases, execution of the
  process tests, interrupted migration recovery against legacy copies, and final
  V1/V2 ledger balance/row-count evidence are still required.

Last confirmed CI evidence: run `49340168304` for commit
`1bce2ec46a8ebfca7ce3fbf10d8bd864e7fa8741` completed before runner
allocation; both jobs had `runner_id=0` and zero steps. Subsequent commits are
not covered by that run. No pytest, Ruff/mypy, Windows startup, typecheck or
frontend build success is claimed.


## P2-3 follow-up: V1 bond-profile repository extraction (2026-12-14)

The V1 bond-profile persistence slice now has a canonical adapter at
`backend/infrastructure/persistence/repositories/v1_bond_profiles.py`:
`SQLiteV1BondProfileRepository`. It owns the existing SQL for current bond
profiles, observed profile history, observed lifecycle-event history, industry
mapping updates and profile statistics. The legacy
`stock_analysis.store` functions remain as signature-preserving facades and
share the original V1 connection factory; no table, key, column, source label,
observation timestamp rule or as-of behavior was intentionally changed.

Regression coverage was added in `tests/test_v1_bond_profile_repository.py`.
Existing store-level profile-history and event-history tests continue to
exercise the compatibility facade. These tests are committed but have not
executed because the current Actions jobs still fail before runner allocation.

At this point those responsibilities have dedicated adapters or application services. The V1 and V2 database identities remain separate. Repository extraction does not imply that the shared Unit of Work is injected into every V1/V2 write workflow.


The same P2-3 slice also extracted append-only V1 market-tick persistence to
`backend/infrastructure/persistence/repositories/v1_market_ticks.py`.
The repository owns snapshot append, bounded history reads, retention pruning
and persisted-data freshness health queries. Legacy `store.py` entry points
remain as wrappers; the existing `@timed` instrumentation, 100-day retention
default, SQL table/column layout, code zero-padding and query ordering remain
at the compatibility boundary. New repository tests cover normalization,
append/read behavior, freshness metrics and retention pruning.

This extraction does not move the separate `sync_state` row or its
`tick_status()` projection, and it does not change V1 DDL initialization.
The market-tick table's existence and additive migration remain owned by the
V1 database initializer.


A further V1 slice extracted `snapshot` and `selection_snapshot` SQL to
`backend/infrastructure/persistence/repositories/v1_snapshots.py`.
The adapter preserves DataFrame JSON serialization, updated-at timestamps,
malformed-snapshot fallback, selection snapshot first-observation semantics,
capture-phase validation, date/profile filters and existing result shapes.
Legacy `store.py` functions delegate through a lazy repository using the same
V1 thread-local connection factory. New direct repository tests cover snapshot
round trips, selection snapshot idempotency and validation; existing
`tests/test_selection_snapshots.py` remains the compatibility-facade suite.

The V1 store now delegates market bars, bond profiles, market ticks, snapshots,
universe persistence, static and dynamic backtest pools, sync-state, legacy
fusion-strategy versions and bond query/coverage operations to Infrastructure
repositories or Application services. Remaining Store orchestration is limited
to compatibility wrappers, calendar refresh state, WAL checkpoint and
status-cache orchestration; schema lifecycle is Infrastructure-owned.


The V1 universe persistence boundary has also been extracted to
`backend/infrastructure/persistence/repositories/v1_universe.py`.
It owns the existing `universe`, `universe_snapshot` and `fetch_log`
SQL operations. The compatibility facade still reads the existing
`stock_industry.json` cache and constructs the same row payload; file/cache
orchestration has not been pushed into the repository. The existing update
rule that preserves a previously known industry when the incoming snapshot
has no industry remains intact. Direct repository tests cover upsert,
industry preservation/update, snapshot counts and daily fetch markers.

Dynamic backtest-pool evaluation, fusion versions, sync state and minute-bar pruning have since been extracted. The remaining Store surface is a compatibility facade plus calendar refresh state, WAL checkpoint and status-cache orchestration; DDL ownership is in Infrastructure.


Small operational synchronization documents are now persisted through
`backend/infrastructure/persistence/repositories/v1_sync_state.py`.
The adapter retains the existing `sync_state` table, JSON encoding,
`INSERT OR REPLACE` semantics and corrupt/missing JSON fallback. The legacy
`save_sync_state` / `load_sync_state` functions delegate to it, and
`tick_status()` remains a read-side compatibility projection. Direct tests
cover JSON round trips and corrupt/missing state.


Legacy V1 fusion-strategy version persistence has been moved to
`backend/infrastructure/persistence/repositories/v1_fusion_strategies.py`.
The adapter retains the existing append-only version table, per-strategy
`MAX(version)+1` allocation under `BEGIN IMMEDIATE`, JSON encoding with
`allow_nan=False`, latest-version ordering and explicit historical-version
reads. The old `store.py` functions remain facades. Direct tests cover
version immutability, latest/historical reads and rejection of non-finite JSON;
the existing fusion strategy store suite remains the compatibility test.


Static V1 backtest-universe persistence has been extracted to
`backend/infrastructure/persistence/repositories/v1_backtest_pools.py`.
The adapter now owns static pool validation and persistence, latest pool
listing, point-in-time snapshot reads, snapshot-range queries, explicit
deletion, local bond trading-date lookup and the combined bond-universe code
projection. Dynamic-pool evaluation/capture and filter validation remain in
the transitional application-facing store path for a separate use-case
extraction. Direct repository tests cover static pool snapshots, invalid
codes, active/delisted/all code lists, deletion and real stored trading dates.


`SQLiteV1MarketBarRepository` owns minute-bar pruning. Its module defines
`MINUTE_RETAIN_DAYS` once. The collector retains five stored dates of 1m bars,
30 of 5m, 15m and 30m bars, and 120 of 60m bars. The
`store.prune_minute_bars()` entry point delegates to the repository. The SQL
rule uses the Nth most recent distinct stored date per period. Weekends and
holidays without bars do not consume the retention window. Unknown periods
remain untouched. A direct repository regression test covers
the configured window and conservative handling of unknown periods.


### Current V1 repository ownership after the follow-up slices

| Adapter | Responsibilities now delegated from `stock_analysis.store` |
|---|---|
| `v1_database` | Thread-local V1 connection and schema initialization/migrations |
| `v1_market_bars` | Daily/minute bar reads/writes, cursor pages, volume provenance, configured retention pruning |
| `v1_bond_profiles` | Bond profile upserts, observed profile/event history, industry mappings and profile statistics |
| `v1_market_ticks` | Tick append, history reads, retention pruning and persisted-data freshness |
| `v1_snapshots` | General snapshots and first-observation selection snapshots |
| `v1_universe` | Universe SQL, fetch markers and universe industry updates |
| `v1_sync_state` | JSON synchronization state |
| `v1_fusion_strategies` | Immutable legacy fusion strategy versions |
| `v1_backtest_pools` | Static backtest pools, point-in-time snapshots, code projection and stored trading dates |
| `v1_dynamic_backtest_pools` | Dynamic pool rule definitions, point-in-time evaluation snapshots and rule history |
| `v1_bond_queries` | Bond profile search, active/universe code projection and coverage statistics |
| `v1_store_status` | Overview status counts, market-tick status and health projections |
| `v1_strategy_selection` | Combination selection run/item/change persistence, schema compatibility and transactional writes |
| `v1_dynamic_backtest_pools` | Dynamic pool rules, point-in-time candidate reads and snapshot writes |
| `v1_bond_queries` | Bond search and overall/per-day daily-bar coverage |
| `v1_store_status` | Overview counts, DB file size and tick sync-state projection |
| `v1_minute_bar_port_adapter` | Compose market-bar persistence with TTL/calendar policies for the Application minute-sync port |

All listed V1 repositories use the same V1 database file and connection factory; dynamic-pool capture uses a caller-owned UoW connection. The Store module is retained as a compatibility facade. No V1/V2 merge or cross-database transaction was introduced.


## Follow-up: dynamic pool and bond query ownership

The V1 persistence extraction now also separates the remaining high-level
selection/backtest read paths:

| Adapter / service | Responsibility |
|---|---|
| `v1_dynamic_backtest_pools` | Dynamic pool rule persistence, candidate-row query, immutable point-in-time snapshot write |
| `application.services.dynamic_backtest_pools` | Filter validation, point-in-time metric evaluation, unknown-metric handling and capture orchestration |
| `v1_bond_queries` | Bond profile search, overall daily-bar coverage and per-trading-day coverage audit |

The legacy `store.py` functions remain stable facades. Dynamic-pool evaluation
still refuses to persist a snapshot when any required metric is unknown or the
candidate set is empty. Historical evaluation queries only the exact requested
date's daily bars and ticks; it does not silently substitute current/future
market values. Bond coverage reads remain bounded and chunk selected codes to
avoid SQLite parameter limits.

This is still a staged extraction. `store.py` retains V1 schema bootstrap
delegation, exchange calendar policy, compatibility wrappers and a few
cross-domain convenience projections. The next transaction phase must prove
that repositories can participate in one explicit Unit of Work without their
legacy context-manager scopes committing a caller-owned transaction.


### First V1 Unit of Work integration

The dynamic backtest-pool close capture now uses the shared
`SQLiteUnitOfWork` against the existing V1 `store.db` path. Its point-in-time
candidate read, rule read and snapshot write share the same explicit
`BEGIN IMMEDIATE` connection. The V1 repository accepts a caller-owned
connection for those operations and does not open nested connection context
managers when one is supplied. An injected failure after the snapshot INSERT
must roll back the write. This is the first concrete V1 UoW integration, not
yet a claim that every V1/V2 workflow has been migrated.

The V1 UoW keeps the legacy database's 30-second busy timeout and does not
enable foreign keys or alter journal mode. The V2 database remains a separate
file with its own repository and transaction ownership. Cross-database atomic
transactions are explicitly out of scope.


### V1 DDL initialization audit update

The V1 base schema bootstrap no longer uses `sqlite3.Connection.executescript`,
whose implicit pre-script commit can leave a partially applied schema outside
the migration transaction. It now routes the base DDL through the shared
`execute_schema_transaction` helper under the existing initialization lock.
The additive compatibility migration remains a separate `BEGIN IMMEDIATE`
transaction under the same lock and rechecks table columns while holding the
SQLite write lock. Reopening an initialized file and concurrent cold-start
threads now have dedicated regression tests.

The two transactions are intentionally kept separate because
`PRAGMA journal_mode=WAL` must be set outside a transaction. A later P2-4
pass must still validate real legacy database copies, process-level contention,
interruption between base DDL and additive migration, and schema drift against
the actual runtime files. No user database was migrated or modified by this
source change.


### V1 operational status projections

The remaining overview/status SQL has moved to
`v1_store_status.py`. It owns the universe/bar count projection, database
file-size observation and tolerant decoding of the `market_tick` sync-state
document. The 30-second in-process status cache remains in the legacy facade
to preserve response freshness and existing API behavior. Tests cover count
projections, tick state and corrupt-state fallback.


A further cold-start failure-path fix now closes the newly opened V1 connection
if WAL setup, base DDL, or additive migration fails before the thread-local
connection is published. A regression test injects a base-DDL failure and
asserts that the connection is closed and no thread-local connection is left
behind.


### Explicit V1/V2 file-isolation regression

A new test creates independent V1 and Strategy V2 database files, commits
writes through separate `SQLiteUnitOfWork` instances with each store's
connection policy, and verifies that neither schema nor row set appears in the
other file. This protects the no-merge/no-cross-file-atomicity invariant. It is
a temporary-file test only; final validation still needs schema fingerprints
and data/ledger audits against copies of the actual runtime databases.


The application transaction contracts now distinguish a generic
`UnitOfWork` from `ConnectionUnitOfWork`, which explicitly exposes the
single-database connection required by repository methods that join the same
transaction. The dynamic-pool application service depends on the connection-
aware contract rather than an untyped context manager. The concrete SQLite
implementation is tested against both runtime-checkable protocols.


A spawn-based multiprocess cold-start test has been added for V1 schema
initialization. Independent processes synchronize before opening the same new
database, then verify the shared schema and additive minute-bar columns. This
extends the thread-level race test to process-local locks plus SQLite's
cross-process `BEGIN IMMEDIATE` serialization. It is committed but remains
unexecuted while Actions has no allocated runner.


The V1 WAL checkpoint operation has also moved into
`infrastructure.persistence.sqlite.v1_database`; the legacy
`store.checkpoint()` delegates to it. This removes the last direct PRAGMA
write from the Store facade. The database adapter owns the warning/debug
logging and retains the existing `wal_checkpoint(TRUNCATE)` behavior.


### Read-only database schema audit utility

`infrastructure.persistence.sqlite.schema_audit` now provides
`capture_database_snapshot()` and `compare_database_snapshots()`. The
capture path opens an existing file with SQLite `mode=ro` and
`query_only=ON`, then records a deterministic SHA-256 schema fingerprint,
table columns, indexes, foreign keys, triggers/views, page/freelist counts,
journal mode and user_version. Optional row counts are explicit because
counting every table in the 90 MB-class legacy database can be expensive.
The comparison reports added/removed/changed schema objects and row-count
deltas. Tests verify fingerprint stability, schema differences and that
read-only capture does not modify the database file.

This utility is ready for use against user-supplied safe copies; no production
database path is opened automatically by the application or this migration.


A Strategy V2 schema-idempotency regression now initializes the strategy,
suite and paper-account repositories against one isolated V2 file, captures
its schema fingerprint and row-count baseline, reopens all three repositories,
and asserts both remain unchanged. It deliberately does not impose the V1 WAL
or timeout policy on V2; the two database policies remain independently
configured.


The V1 cold-reopen test now also captures the schema fingerprint and table
row-count baseline before and after the second initialization and asserts exact
parity. Together with the V2 reopen test, this gives isolated schema-idempotency
coverage for both database identities.


The audit module also exposes a read-only CLI (run with the backend package
root on `PYTHONPATH`):

```powershell
$env:PYTHONPATH = "E:\stock-analysis\backend"
python -m infrastructure.persistence.sqlite.schema_audit E:\audit\store.db --backup-to E:\audit\store-safe.db --row-counts --output E:\audit\store-report.json
python -m infrastructure.persistence.sqlite.schema_audit E:\audit\strategy_v2.db --backup-to E:\audit\strategy_v2-safe.db --row-counts --output E:\audit\strategy-v2-report.json
python -m infrastructure.persistence.sqlite.schema_audit E:\audit\store-before.db E:\audit\store-after.db --row-counts --output E:\audit\store-comparison.json
```

It accepts one database for a schema snapshot or two versions of the same database for a schema comparison; do not compare V1 `store.db` directly with the separate Strategy V2 database. `--row-counts` is opt-in, and the report output is rejected if it resolves to an audited database path.


### V2 transaction boundary decision

Strategy V2 remains on its own database path and retains repository-owned
`BEGIN IMMEDIATE` transactions for atomic operations such as suite snapshot
plus audit-event insertion and paper-account order/fill/ledger mutations.
Long-running `BacktestRunService` orchestration is intentionally not wrapped in
one outer transaction: created/running/blocked/failed transitions and each
ledger event must remain durably observable across process interruption.
A future V2 connection-aware UoW is appropriate only for a bounded operation
that genuinely spans multiple V2 repositories and can be rolled back as one
business unit; it must not encompass an entire backtest or live simulation.


The V1 market-bar repository's own SQL page clamps were aligned with the
Application warm-up budgets: minute history is bounded at 20,000 rows and
daily history at 10,000 rows. This preserves a hard query/memory ceiling while
allowing the largest supported 60-minute and weekly pages to receive enough
source bars. Direct repository tests assert both caps.


The optional `--backup-to` uses SQLite's online backup API against a read-only
source connection, so committed WAL content is included without copying a
possibly stale main database file. It writes to a temporary `.partial` file,
runs `PRAGMA integrity_check`, then atomically publishes the safe copy; it
refuses to overwrite existing destinations and removes partial output on
failure. It accepts exactly one source database per invocation.


A source-level scan of the current `stock_analysis.store` facade finds no
remaining SQL statements or direct PRAGMA operations. Reads/writes are delegated
to Infrastructure repositories; WAL checkpointing delegates to
`v1_database.checkpoint`. The module retains only legacy public function
signatures, repository/service composition, trading-calendar refresh state,
and the 30-second overview cache. This is a source-boundary result, not a
runtime parity claim.


The WAL backup test now snapshots the source main-file and WAL bytes before
backup and asserts both remain unchanged afterward, in addition to verifying
the committed WAL row appears in the safe copy and the destination integrity
check succeeds.


## P2-4 SQLite database-target audit: shared in-memory lifetime

The audit found a concrete lifecycle defect in V2 repository constructors:
several repositories accepted `:memory:`, initialized schema on one connection,
closed it, and then opened a fresh connection for each operation. Plain SQLite
in-memory databases are connection-local, so the constructor's schema vanished
and later repository calls saw an empty database. This was not a V1/V2
cross-database issue; it was a repository connection-lifetime contract defect.

A shared `SQLiteDatabaseTarget` now converts each requested in-memory database
to a unique `file:...mode=memory&cache=shared` URI and retains an anchor
connection for the target lifetime. Each target gets an isolated database.
V2 strategy, suite, paper-account, monitor-pool, backtest-run, backtest-report,
review-report, review-parity and external-broker-evidence repositories, plus
the V1-to-V2 migration manifest/archive/research repositories, now use this
target. The durable backtest-job repository continues to reject `:memory:`
explicitly because a persistent worker queue must be file-backed. The SQLite
Unit of Work now recognizes shared-memory SQLite URIs as URI connections.

Regression tests cover schema survival across short-lived connections,
database isolation between targets, repository constructor bootstrap, and
Unit-of-Work commit visibility. These are committed test cases, not yet
executed: the GitHub Actions Runner allocation issue still blocks test evidence.

This correction does not alter either configured production database path,
schema contents, journal mode, timeouts, or the separation between V1 and V2.


## V1 thread-local connection identity

The V1 connection owner now keys its thread-local connection by the requested
absolute database path instead of treating one thread as having one universal
connection. Switching a thread from one V1 database path to another closes the
old connection and opens the requested file; a previously closed cached
connection is also detected and reopened. This prevents test/runtime path
overrides from silently continuing to read or write the previous database.
Regression coverage exercises path switching and closed-connection recovery.


The V1 selection-run repository now executes its multi-table run/item/change
write through `SQLiteBorrowedConnectionUnitOfWork`: the UoW owns
`BEGIN IMMEDIATE`/commit/rollback while the V1 thread-local database owner
retains connection lifecycle. This preserves in-memory connection injection
for tests and production's shared V1 connection semantics. The existing
path-owning `SQLiteUnitOfWork` remains available for use cases that should
open and close a dedicated connection.


## P2-4 follow-up: failed-commit rollback guarantee

A final Unit-of-Work failure-path review found that the SQLite Unit of Work exit
path rolled back when the body raised, but did not explicitly roll back when
connection.commit() itself raised. Deferred foreign-key constraints can fail
at commit time while the SQLite transaction remains active. The owned
connection would then be closed with an uncommitted transaction rather than
following the explicit rollback contract.

The exit path now catches commit failures, rolls back if the transaction is
still active, re-raises the original failure, and closes the owned connection.
Regression tests exercise both the path-owning and borrowed-connection UoW
using deferred foreign-key violations. The borrowed implementation already
had commit-failure rollback; its new test locks that behavior in.

This is a targeted transaction-integrity correction. It does not widen any
transaction scope, alter repository write boundaries, or combine the V1 and V2
database files. The new tests are committed but still require an actual test
runner before this change can be accepted.
