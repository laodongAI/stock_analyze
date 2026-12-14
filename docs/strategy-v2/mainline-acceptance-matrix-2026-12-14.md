# Strategy V2 Mainline Acceptance Matrix — 2026-12-14

## Baseline

- Repository: `laodongAI/stock_analyze`
- Branch: `main`
- Baseline commit audited: `91606696c8e737b0e5d2cba4ee2ffa85c664dc1d`
- Existing execution tracker: [Issue #19](https://github.com/laodongAI/stock_analyze/issues/19)
- Existing source audit: [audit-2026-12-14.md](./audit-2026-12-14.md)

This matrix is an acceptance register, not a claim that runtime validation has passed. Source presence, test-file presence, and successful orchestration with mocks are not production/runtime evidence.

## Review arithmetic and deduplication

The supplied eight category totals are 9 + 14 + 11 + 9 + 8 + 8 + 8 + 5 = **72 entries**, not 62. The headline total must remain disputed until the source list is reconciled. Several entries describe the same root cause across categories:

| Root cause | Review references to merge | One acceptance item |
|---|---|---|
| Risk evidence and fail-closed behavior | A1, A8, C9, E4, E8 | M-01 Risk evidence classification and legal OOS path |
| Indicator semantics | A5, A6, D2, G3 | M-02 Versioned indicator contract and golden vectors |
| Idempotency/execution identity | B5, E3, G2 | M-03 Canonical event identity and execution state contract |
| Navigation/dead component | A9, B10, F7, G6 | M-04 Route/component dependency audit and information architecture |
| Traceability/governance | B12, B13, H3, H5 | M-05 Requirement-to-evidence matrix and document sync |
| Duplicate schema ownership | A7, G8 | M-06 Single schema ownership and migration tests |
| V1/V2 review migration | A2, B8, B9, G1, E6 | M-07 Review parity, evolution/regression migration, V1 read-only baseline |
| Drawdown presentation | C4, F2 | M-08 Equity/drawdown API-to-chart acceptance |

Do not report “62 confirmed defects”. Use three separate counts in future reports: raw observations, deduplicated root-cause items, and confirmed defects after evidence review.

## Evidence status vocabulary

- **SOURCE_CONFIRMED**: implementation or gap verified in the pinned source.
- **TEST_DEFINED_NOT_RUN**: test exists but no successful execution record is available.
- **RUNTIME_NOT_DEMONSTRATED**: no real-data end-to-end evidence.
- **PARTIAL**: some of the required contract exists; list exact missing behavior.
- **NEEDS_REPRO**: claim requires a reproducible failing test, query plan, trace, or runtime sample.
- **ACCEPTED**: all listed acceptance evidence is attached and independently reviewable.
- **BLOCKED**: external prerequisite prevents execution; do not reinterpret as pass/fail.

## Priority acceptance matrix

| ID | Review refs | Requirement / acceptance | Source anchor | Required evidence | Initial status |
|---|---|---|---|---|---|
| M-01 | A1,A8,C9,E4,E8 | Risk review distinguishes environment-not-ready, invalid/stale data, and strategy violation; remains fail-closed. A real legal OOS sample must pass without bypasses and bind report hash, suite version, snapshot, and run. | `backend/strategy_v2/application/risk_review.py`; `infrastructure/suite_repository.py`; risk/backtest services | Real historical OOS fixture, persisted report and hash verification, approval/snapshot/run DB consistency; negative tests for each error class | PARTIAL — preflight and context-builder DB/environment/market-data/contract/risk-state failures remain fail-closed. Every context-builder failure persists diagnostic ID, source file/line/function, exception type, bounded stack and fingerprint. Malformed latest tick mappings, blank latest stock mappings and malformed profile-history JSON now fail closed as market-data errors rather than silently falling back to stale mappings. Real V1 DB/OOS acceptance remains RUNTIME_NOT_DEMONSTRATED; tests TEST_DEFINED_NOT_RUN |
| M-02 | A5,A6,D2,G3,C11 | Each feature has a versioned formula, units, warm-up, missing-data policy, timeframe/alignment rules, and golden vectors. Preserve distinct volume-ratio definitions; do not silently replace one formula with another. Add BOLL only after its formula/API/node/UI contract is defined. | `backend/strategy_v2/indicators/service.py`; `stock_analysis/indicators.py`; `stock_analysis/strategy_set_rules.py`; `stock_analysis/strategy_selection.py` | Executed parity/golden-vector tests; warm-up, zero-volume, missing-volume, timezone and stock/bond alignment tests | PARTIAL — fixed relative-strength interval stretching across missing stock Bars; added equivalent-timezone duplicate and stock-alignment-gap tests; all new tests await CI execution |
| M-03 | B5,E3,G2,G5 | Define canonical identity for decision/order/fill/cancel/ledger events; idempotent retries must not duplicate cash, position, or fills. Preserve partial-fill and restart-recovery semantics. | V1 strategy-set and V2 execution/paper repositories | Cross-path contract tests, duplicate/reordered event tests, restart/replay ledger reconciliation | PARTIAL — added read-only full reconciliation of cash, frozen reservations, order/fill quantities, weighted cost, entry fees, realized PnL, positions, equity arithmetic and FILL_APPLIED events; added orphan-fill detection and five-round multi-process fill/cancel races. Process-death recovery injects termination before event INSERT, before the target fill transaction COMMIT (armed only after fill INSERT), and immediately after COMMIT. Added five-round, four-worker cancel/expire races with single terminal event, single reservation release and full ledger audit, alongside five-round eight-worker fill/cancel races. All remain TEST_DEFINED_NOT_RUN; executed stress evidence remains open |
| M-04 | A9,B10,F7,G6 | Map routes, inbound links, components, APIs, permissions and tests before any removal. Consolidate user journeys only after replacement workflows pass. | `frontend/src/router/index.ts`; strategy center views | Route graph, component import graph, navigation usability acceptance; redirect/backlink tests | PARTIAL |
| M-05 | B12,B13,H3,H5 | Every requirement maps to code, API, page, persistence, automated test, runtime evidence, owner and status. Keep source audit and implementation status synchronized. | `docs/strategy-v2/audit-2026-12-14.md`; Issue #19 | Complete traceability rows and evidence links; no status inferred from file existence | PARTIAL |
| M-06 | A7,G8 | One authoritative schema owner per table; migrations are ordered, repeatable, and tested against existing databases. | `stock_analysis/strategy_run_ledger.py`; `stock_analysis/fusion_live.py`; `backend/strategy_v2/infrastructure/paper_account_repository.py` | DDL comparison, old-schema migrations preserving rows, schema fingerprint, rollback and multi-worker initialization tests | PARTIAL — legacy paper-order/fill and V1 signal_id fixtures plus six-worker legacy-schema migration are defined. Paper-account initialization now runs base DDL, ALTERs, triggers and indexes in one BEGIN IMMEDIATE transaction (replacing executescript autocommit behavior); a deliberately invalid duplicate execution_sequence index test verifies failed upgrades roll back added columns, triggers and indexes while preserving rows. These are synthetic fixtures, not historical production DB copies. Real DB-copy migration and multi-worker runs remain blocked pending database snapshots; tests TEST_DEFINED_NOT_RUN |
| M-07 | A2,B8,B9,G1,E6,E7 | Review-metric parity must run against the same persisted trade/event sample and pinned V1 version. Explain every delta. Then migrate evolution/regression capability; keep V1 read-only until accepted. Do not call review parity strategy/return parity. | `review_parity_service.py`; `native_review.py`; `trade_reconstructor.py`; `paper_account_repository.py`; V1 review/evolution modules | Completed real V2 run and original report, immutable evidence hashes, same run/snapshot trade reconstruction, pinned V1 version, persisted parity report, per-field diff explanation; same-condition regression report | PARTIAL — native review now verifies MFE/MAE timestamps against same-run/symbol market Bars and entry/exit interval; production review API resolves all four bindings against immutable asset/version/type/content_hash records. Review API cross-checks decision-evidence manifest and order list, report fills, persisted account fills and per-Bar decision fills, then independently rebuilds FIFO rounds from persisted fills and run-scoped market evidence. Added an end-to-end test that creates a completed persisted BacktestRunner report and invokes the production native-review handler. Real production historical data and V1 parity remain RUNTIME_NOT_DEMONSTRATED; tests TEST_DEFINED_NOT_RUN |
| M-08 | C4,F2 | Render existing equity and drawdown series with explicit fee/capital/time semantics. Do not claim single-symbol series proves multi-bond portfolio equity. | `application/backtest_runner.py`; report API and V2 frontend | API contract test plus browser evidence; separate multi-bond portfolio ledger acceptance | PARTIAL |
| M-09 | B4,C5,F1 | Expose separate signal, decision-bar, order-submit, fill, cancel/expire timestamps and partial-fill sequence. Validate gap/limit/suspension/expiry/delisting behavior. | execution model; V1 order/fill store; ledger API/UI | Event-timeline fixture with multiple fills and nullable legacy fields; execution scenario tests | PARTIAL |
| M-10 | B1,B2,B7,C1,F3,F4 | Expand bond-aware nodes and graph editor only with node schema/version, AST path, typed inputs/outputs, unknown-state behavior and node effectiveness attribution. | `domain/builtin_nodes.py`; `ExpressionBuilder.vue`; review evidence | Node contract tests, graph serialization round-trip, node-level OOS statistics with sample counts | SOURCE_CONFIRMED gap; analytics RUNTIME_NOT_DEMONSTRATED |
| M-11 | C2,C3,F5,F6 | Add monthly/yearly return distribution, holding-period/frequency, loss Pareto and regime-grouped results using persisted trade/equity facts. | review/backtest report services | Calculation tests on hand-calculated fixtures; chart/API acceptance | NEEDS_REPRO |
| M-12 | C6,C7,C8,D1,D3,D4,D6,D7,D8,D9,E1,E2,E5 | Improve bond risk context, market-data access, durable operational metrics and measured performance. Every index/cache/refactor requires representative SQL/profile baselines and write-cost checks. | data/store/http/ops modules | EXPLAIN QUERY PLAN, benchmark before/after, DB lock and worker metrics, API payload measurements, service recovery drill | NEEDS_REPRO |
| M-13 | A3,A4 | Verify direct-call and HTTP-call contracts separately. Router functions must not leak FastAPI Query objects into domain calls; providers must return the declared typed object or a documented adapter. | `backend/strategy_v2/api/router.py`; `v1_strategy_feature_provider.py`; `v1_backtest_context_builder.py`; `decision_runtime.py` | Direct invocation tests, FastAPI TestClient tests, runtime type assertions and provider fixtures | PARTIAL — A3 source defect fixed and regression test added; A4 typed-object mismatch not confirmed in the inspected path (provider returns dict, consumer contract is Mapping); CI pending |
| M-14 | H1,H2 | CI must produce real job steps and logs for full backend pytest and frontend typecheck/build. A runner initialization failure is BLOCKED, not a green test and not a pytest failure. | `.github/workflows/ci.yml` | Non-empty job steps, uploaded diagnostic artifacts, test counts/exit codes and build result on pinned SHA | BLOCKED pending Actions execution |

## CI baseline and immediate action

Workflow source already defines backend `python -m pytest -q` and frontend `pnpm run build` (including the configured frontend typecheck/build script). The subsequent runs [#2922](https://github.com/laodongAI/stock_analyze/actions/runs/49216334177) and [#2923](https://github.com/laodongAI/stock_analyze/actions/runs/49216338251) also failed before any step ran. Raw GitHub job payloads show `steps: []`, `runner_id: 0`, `runner_name: ""`, and the requested label `ubuntu-latest`; #2922 backend failed while its frontend job was cancelled, and both #2923 jobs failed. Fetching step summaries returned empty arrays and job-log downloads returned 404. This is strong evidence that no runner was allocated to either job; it is not evidence of pytest/build failure.

Stop blind retries and do not change workflow YAML to disguise the infrastructure failure. Repository source and this connector cannot inspect GitHub-hosted runner provisioning, account billing/concurrency limits, or GitHub service-side diagnostics. Follow-up runs #2925 (49216521894) and #2926 (49216525703) repeat the same condition: #2925 jobs have runner_id=0/empty runner_name and no steps; #2926 backend has runner_id=0/no steps while frontend remains queued without runner assignment. The repository owner must inspect the Actions run details and account/repository Actions availability. Keep M-14 BLOCKED until a run has a non-empty runner identity, steps, logs, test counts/exit codes, and build result.



- Latest follow-up run #2937 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49217527195), commit `9e9be4f9ed8049e362afec2f5f6b150576466b1d`) repeats the same infrastructure failure: both jobs completed as failure in about one second, with `runner_id=0`, empty `runner_name`, and `steps=[]`. No pytest or frontend build step ran. Do not interpret this as a code-test failure or a pass; M-14 remains BLOCKED.

## Source audit progress — M-02 and M-13 (2026-12-14)

### M-13 Router/provider contract

- Confirmed A3 in source: `list_nodes` and other router handlers used `Query(...)` objects as Python default values. A direct call such as `list_nodes()` could receive FastAPI metadata objects instead of normal Python values; existing catalog tests passed `category=None` explicitly and therefore did not cover omitted defaults.
- Fixed by using `Annotated[..., Query(...)]` with ordinary Python defaults across every `Query` parameter in the router. A follow-up scan caught and fixed one remaining `limit=Query(default=2000, ...)` on the decision-evidence route.
- Added `test_node_catalog_direct_call_uses_python_defaults` and `test_node_catalog_http_route_resolves_query_defaults`, covering both direct Python invocation and FastAPI HTTP binding.
- Commits: initial router fix `bcb39f197accbbe8028de22b05e4bd0acb914adf`; initial direct-call test `f23fb50dff7d3ba84de5c2dacd8fcc0a8b8ab7a2`; final router sweep `d9d2b808673c1f0bafcded22c822b822c4bb864b`; HTTP/direct regression tests `9161503bf1f4b8211e5e5c45a0506c4c4ebf30d9`.
- A4 is not confirmed by the inspected V1 backtest path: `V1StrategyFeatureProvider.build` returns `dict[str, Any]`, `V1BacktestContextBuilder` consumes it as a mapping, and `DecisionContext.features` is declared `Mapping[str, Any]`. Existing provider tests assert dictionary feature payloads. This does not prove every provider consumer is correct; keep A4 open for complete call-site audit rather than calling it a confirmed defect.
- Source scan now finds no router `Query(...)` defaults outside `Annotated` metadata. Neither fix nor tests are accepted until CI actually executes.


- The V1 cancellation source/test commits also triggered CI run #2940 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49217649002), test commit `c773acbfeed14a7c8d5ce1fa7a5ab8218c323942`). Both backend and frontend jobs again completed as failure with `runner_id=0`, empty `runner_name`, and `steps=[]`; no test or build command executed. This confirms the continuing runner-allocation block, not a code-test result.


- Latest CI run #2947 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49217939476), fill replay test commit `cd9c5b7dcff8819f60ee9f313d4fc967155f8573`) again failed before runner allocation: both backend and frontend jobs show `runner_id=0`, empty `runner_name`, and `steps=[]`. No pytest/typecheck/build command ran.


- Latest CI run #2953 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49218061518), event replay regression test commit `bbc9eb6647d908fd55412f045e308f88665e305a`) again has both jobs fail before runner allocation: `runner_id=0`, empty `runner_name`, and `steps=[]`. No backend tests or frontend build ran.


- CI run #2958 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49218183877), triggered by migration regression test commit `3a0c5c98680ebb77c32eb82bb7396b79606623bc`) also failed before runner allocation: both jobs have `runner_id=0`, empty `runner_name`, and `steps=[]`; no tests/build executed.

### M-02 Indicator semantics

- V2 KDJ matches the V1 formula: rolling high/low with `min_periods=1`, flat-range RSV fallback 50, K/D exponential smoothing `alpha=1/3`, and J=`3K-2D`. The V2 indicator test compares the full history against V1 KDJ. MACD, RSI and ATR also have formula-compatibility assertions. These are source/test definitions, not executed test results.
- Volume metrics are not interchangeable duplicates: V2 `volume_ratio` is current volume divided by a rolling arithmetic mean with source/unit/mode/timeframe trust checks; legacy day-trade volume confirmation uses a 20-bar rolling mean with a 5-bar minimum; strategy-set intraday `_slot_vol_ratio` compares against the median of prior days at the same time slot, with `_roll_vol_ratio` fallback using a prior-bar median; selection scoring compares the latest daily volume with the preceding two daily bars' mean. Preserve these as separate named features and document window, shift, aggregation, units and minimum sample count.
- Do not unify formulas until the feature names, strategy consumers and historical decision parity are mapped and tested.


## Source audit progress — M-01 legal OOS path (2026-12-14)

- The source does not support the blanket claim that OOS approval is structurally deadlocked. `SQLiteSuiteRepository.create_research_snapshot` freezes an unapproved immutable suite version without approval/risk evidence and records a research-only snapshot. `BacktestRunService.run` accepts that path, validates the research snapshot shape/hash, and enforces `out_of_sample_start` strictly after the immutable suite version's creation time.
- The research run then performs V1 data preflight, builds point-in-time contexts through `V1BacktestContextBuilder`, and invokes the backtest runner with `window_type=out_of_sample`. A successful persisted backtest report can be loaded by `BacktestReportRepository.get_report`, which recomputes and verifies the report SHA-256 before `RiskReviewService` evaluates it.
- Risk review checks the same suite hash, passed run status, read-only/point-in-time provenance, ready preflight, OOS flag, OOS start after suite freeze, window bounds, at least 100 samples, balanced ledger, drawdown and trade-loss limits, next-executable-Bar fill rule, and report hash presence. `SQLiteSuiteRepository.approve` independently checks the persisted risk-report hash and suite binding and requires the passed `BACKTEST_OOS_AFTER_FREEZE` check before issuing approval. The production snapshot is only created from that approval.
- Existing `test_research_backtest_report_can_feed_suite_risk_review` exercises this legal path end-to-end at service level; `test_service_rejects_user_declared_oos_before_suite_freeze` covers the temporal negative case. However, both use `FakePreflight`/`FakeBuilder` and synthetic contexts. They do not prove that the configured V1 market database has complete historical bars, event/tick history, valid stock mapping, or enough real OOS observations.
- Conclusion: A1 'risk gate has no legal OOS route' is not confirmed by the current source and should not be counted as a confirmed defect. The remaining gap is real-data execution evidence and a fuller negative matrix for environment-not-ready versus stale/invalid data versus strategy/risk violations. No gate was bypassed or weakened.
- Preflight is explicitly read-only and fail-closed: it requires minute/daily bars, historical bond profile/event history, market_tick schema/coverage, trusted volume provenance, and stock mapping/bar coverage. It also states that its checks are coarse-grained; per-Bar freshness, as-of alignment and feature validity are checked later by the context builder. This is intentional layering, but stale/missing per-Bar context currently surfaces as `POINT_IN_TIME_CONTEXT_BUILD_FAILED`/run `failed`, whereas preflight blockers persist as run `blocked`; acceptance should verify that operators can distinguish these environment/data failures from strategy-level risk rejection.


### M-02 test coverage extension (2026-12-14)

- Added `test_indicator_warmup_boundary_is_explicit_at_macd_signal_window`: 34 completed bars remain `warmup`; 35 bars satisfy the current default global warm-up requirement (MACD slow + signal = 26 + 9). This locks the current contract rather than changing formulas.
- Added `test_trusted_volume_ratio_distinguishes_zero_current_volume_from_zero_baseline`: with trusted per-bar `手` metadata, zero volume on the latest bar is a valid ratio of 0 when the rolling baseline is positive; an all-zero baseline remains invalid because division has no denominator.
- Added `test_untrusted_volume_metadata_never_produces_a_volume_ratio`: unknown source, wrong unit, cumulative mode, or mismatched period must produce an invalid/null volume ratio.
- Test-only commit: `c6915683cf5d0e68878588b9f9c2d8d15a8b04f3`. No indicator calculation or trading decision logic changed.
- CI run #2930 (`49216771587`) was triggered by the test commit but again failed with `runner_id=0`, empty `runner_name`, and `steps=[]` for both backend and frontend jobs. The new tests remain unexecuted and unaccepted.



### M-02 alignment correction and boundary tests (2026-12-14)

- Source review found that stock/bond relative strength paired exact timestamps, but then iterated over the surviving matched-pair list. If a stock Bar was missing in the middle, `relative_period=1` could compare two matches separated by more than one bond Bar interval. This silently changed the metric's time horizon.
- Corrected `IndicatorService.calculate` to emit a relative-strength value only when the endpoint bond-Bar index is exactly `relative_period` bars after its matched starting endpoint. Missing intermediate stock observations now leave the affected feature invalid/null; no forward-fill or stretched return window is used.
- Added tests for timezone-equivalent duplicate timestamps and a missing intermediate stock Bar. Existing timezone-aware datetime comparisons already compare instants, so the duplicate check rejects equal instants even when their UTC offsets differ.
- Commits: source correction `c44b1326f55f6e293c89d2c5690431aefbc85026`; tests `2f38f0a17b7091ccbb3def74d5aebf44e53b4c87`.
- These tests are present on `main` but have not run because GitHub Actions jobs still receive no runner. Status remains PARTIAL, not ACCEPTED. Formula compatibility for MACD/KDJ/RSI/ATR and the distinct volume-ratio definitions was not changed.

### M-01 environment/data failure classification follow-up (2026-12-14)

- Confirmed that preflight blockers persist as `blocked`, while any exception from the point-in-time context builder is currently collapsed to run status `failed`, error code equal to the exception class, and reason `POINT_IN_TIME_CONTEXT_BUILD_FAILED`.
- This is fail-closed, but not sufficiently diagnostic: operators cannot reliably distinguish missing/stale historical data, a database access/schema failure, a mapping conflict, or a genuine context-contract violation from the persisted reason alone.
- The preflight's missing-file case is explicit; SQLite open/query errors are not converted into structured readiness blockers in the inspected path. The next implementation should introduce a bounded error taxonomy and preserve the original exception class/message as diagnostic detail, without converting failures into readiness or allowing a run to proceed.
- No code change to the risk gate in this step. Real V1 database/OOS acceptance remains outstanding.



### M-01 preflight database failure persistence (2026-12-14)

- `BacktestRunService.run` now catches `sqlite3.Error` and `OSError` raised while inspecting the configured V1 market database, creates a persisted failed run, and returns a structured blocker:
  - `V1_PREFLIGHT_DATABASE_ERROR` for SQLite access/schema/query failures.
  - `V1_PREFLIGHT_ENVIRONMENT_ERROR` for OS/file access failures.
- The error response deliberately does not expose the host filesystem path or raw SQLite message. It does not label the database ready, convert the failure into a strategy rejection, or proceed to context building.
- Added `test_service_persists_preflight_database_error_as_environment_failure`, using a simulated SQLite lock error and asserting persisted failed state, error code, no context build, and run event.
- Commits: implementation `2d0f40ed85882fcd046a5c0ec07db9b38672e880`; test `48676294e6a5348d267b63d3627c87af6a62f88a`.
- This covers preflight access failures only. Context-builder exception taxonomy and real database/OOS evidence remain open. Test is defined but not run; no CI pass is claimed.

### M-03 execution identity and recovery source audit (2026-12-14)

- V2 `paper_orders.idempotency_key`, `paper_fills.idempotency_key`, and `paper_ledger_events.idempotency_key` are unique; fills and ledger events have update/delete rejection triggers. Order retries compare the full order payload and raise `IdempotencyConflict` when a key is reused with different parameters. Fill retries apply the same payload check.
- `UnifiedExecutionEngine` constructs the order key from run, symbol, timeframe, decision Bar timestamp, bound strategy version, and signal. The order repository binds the order to run/snapshot/version. The engine also detects already-recorded fills for a Bar and progresses the wait counter without replaying the fill after a crash.
- Existing tests cover same-key same-payload retry, conflicting retry, partial fills, replay of the same signal/Bar, engine restart recovery, expiry recovery, and ledger reconciliation. This disproves a blanket claim that V2 lacks idempotency or restart recovery.
- Remaining M-03 work: audit the V1 execution/event path against this contract; test reordered cancel/expire/fill events and crash points across every transaction boundary; verify persisted strategy-version and timeframe identity end-to-end. Keep the status PARTIAL until those are complete and executed.











### M-06 V1 run-ledger schema ownership correction (2026-12-14)

- Source audit found split ownership: `strategy_run_ledger.py` defined the account/order/fill/event DDL, while `strategy_run_execution.py` independently altered `strategy_run_ledger_order` to add `signal_id` and create order indexes. This made the execution service a second schema/migration owner.
- Moved the forward-only `signal_id` column migration and its indexes into `strategy_run_ledger.ensure_schema`. `strategy_run_execution.ensure_schema` now delegates ledger initialization and only initializes the separate signal repository; it no longer owns ledger DDL or ALTER statements. Migration introspection/ALTER/index creation is serialized with `BEGIN IMMEDIATE` so concurrent API workers cannot both race to add the same column.
- Added `test_run_ledger_repository_owns_repeatable_signal_id_migration`, simulating a pre-migration database and verifying the column/indexes are added and repeated initialization is safe.
- Commits: schema owner `8e1048b0787c1aa9dbb3f085719408cdde945d12`; execution delegation `b1227d4c0d6ddb679594bdf02be067158dc02fba`; migration test `3a0c5c98680ebb77c32eb82bb7396b79606623bc`.
- This addresses the identified V1 ledger split only. It does not consolidate the distinct `fusion_paper_*`, `fusion_manual_*`, V1 run-ledger, or V2 `paper_*` domains; they have different lifecycle/identity contracts and must not be merged merely because all are paper-account tables. Migration is test-defined, not runtime-accepted.

### M-03 event ID replay conflict guard (2026-12-14)

- V1 `record_event` previously used `INSERT OR IGNORE` for a duplicate `(run_id,event_id)` and returned the ID without checking whether event type, code, timestamp, or payload matched. A reused event ID with altered audit meaning could be silently swallowed.
- It now serializes the check/insert with `BEGIN IMMEDIATE`; an exact replay is a no-op, while a different event type/code/payload (or a different explicitly supplied timestamp) raises `事件幂等冲突`. If timestamp is omitted, an otherwise identical retry remains idempotent despite the generated timestamp.
- Added `test_record_event_replay_rejects_conflicting_payload_for_same_event_id`.
- Commits: implementation `cdb5cc75a453794895c274d17328f674d1b3c2d3`, serialization `1afac0ff3af84585fe6723d996e91e50deddfbeb`, implicit-timestamp compatibility `961971b9b47fba040171447d75f2a9018040c9b3`; test `bbc9eb6647d908fd55412f045e308f88665e305a`.
- Test is defined but not executed. Cross-event ordering and transaction-boundary crash tests remain open.

### M-03 stale fill replay payload conflict and terminal cursor guard (2026-12-14)

- The V1 fill replay path previously treated any existing `(run_id, fill_id)` as a harmless duplicate without comparing the retried fill's order, code, side, quantity, price, fee, or Bar timestamp. Reusing a fill ID with altered economic content could therefore be silently accepted as a duplicate.
- `record_fill` now compares the persisted economic identity fields. An exact retry remains a no-op; a changed payload raises `成交幂等冲突` before touching cash, position, or order state.
- Added `test_record_fill_replay_requires_identical_payload_for_same_fill_id`, covering both exact replay and changed quantity conflict.
- Together with the preceding terminal cursor guard, the implementation commits are `22ab2ad12014d33d1f2c86bb29845c0dc9458051` and `77ac72c4e66d954db810ff3d61a99c3bd261e401`; tests are `e25690117417237881093623733c17940eb4b43a` and `cd9c5b7dcff8819f60ee9f313d4fc967155f8573`.
- These are deterministic regression tests and remain unexecuted. Full concurrency stress, reordered fill/cancel/expire sequences, and crash recovery at each transaction boundary remain open.

### M-03 stale execution worker versus terminal order race (2026-12-14)

- A further concurrency audit found that `_mark_bar_attempt` updated an order payload by `run_id + order_id` only. A worker that had read a pending order before cancellation could later persist its stale payload after cancellation committed, overwriting `cancel_reason`, released-reservation details, and terminal audit metadata.
- The update now has a compare-state guard: it only writes the bar cursor while the order remains `pending` or `partially_filled`. A stale worker cannot overwrite a cancelled/expired/filled order's terminal payload.
- Added `test_stale_bar_cursor_cannot_overwrite_cancelled_order_terminal_payload`, which cancels an order, invokes the stale-worker cursor write with the pre-cancel payload, and verifies the terminal status, cancellation reason, and released reservation remain intact.
- Commits: implementation `22ab2ad12014d33d1f2c86bb29845c0dc9458051`; test `e25690117417237881093623733c17940eb4b43a`.
- This is a deterministic stale-worker regression test, not a full multithreaded stress test. Event reordering and transaction-boundary crash coverage remain open. Test is defined but not run because Actions has not allocated runners.

### M-03 V1 cancellation retry correction (2026-12-14)

- V1 `cancel_order` previously rejected every retry after the first cancellation because it only accepted pending/partially-filled orders. A caller retry after a lost response therefore received an error despite the cancellation having committed.
- It now treats a repeated cancellation with the same stored reason as an idempotent replay and returns the existing cancelled state without releasing cash again or inserting another event. Reusing the completed cancellation with a different reason raises an explicit idempotency conflict.
- Added `test_cancel_order_same_intent_is_idempotent_and_conflicting_retry_is_rejected`, covering replay, one cancellation event, unchanged cash/frozen-cash, and conflicting intent.
- Commits: implementation `a10b7ba9f93add2637ae9354c0acd65e90494a00`; test `c773acbfeed14a7c8d5ce1fa7a5ab8218c323942`.
- This fixes cancellation-command retry behavior only. Full reordered fill/cancel/expire event tests and CI execution remain outstanding; status remains PARTIAL.

## Execution order

1. M-14: obtain executable CI evidence; diagnose runner initialization if retry remains empty.
2. M-01 and M-13: construct real legal OOS evidence and validate router/provider contracts without weakening risk controls.
3. M-02: version indicator semantics and run golden vectors before changing strategy behavior.
4. M-07 and M-03: parity and event identity contracts before any V1 deletion or state-machine consolidation.
5. M-04/M-05: complete dependency and traceability maps before frontend/navigation cleanup.
6. M-08 through M-12: implement the missing analytics, bond-specific research and measured reliability/performance work.

## Non-negotiable invariants

- All changes target `main`, as requested; each commit must state its evidence and scope.
- No V1 deletion, page deletion, table consolidation, or state-machine merge before parity, dependency, migration and rollback acceptance.
- No weakening or bypassing risk gates to make a sample pass.
- No invented test results, runtime claims, or acceptance status.
- A monitor-pool snapshot is not a multi-bond execution engine.
- Review-metric parity is not strategy-decision or return parity.
- Source/test existence is not test execution; mocked tests are not real-market acceptance.

## Follow-up execution — M-03 / M-06 / M-01 / M-07 (2026-12-14)

### M-03 — V1 reordered lifecycle and transaction rollback coverage

- Added deterministic regression tests for: fill after cancellation (must reject without ledger mutation); partial SELL fill followed by cancellation (preserve the completed fill, remaining position and realized PnL); partial SELL fill followed by expiry (preserve the fill and reconcile the ledger); expiry processing after a fully filled order (must not replace the filled terminal state); and an injected failure while appending the `FILL_APPLIED` event (the fill row, position, order, account cash/PnL and event must all roll back together).
- Test commit: `d3c7ea9839e76e8c689c5cb22583987617424b75`.
- These are SQLite transaction-boundary and event-order regression definitions. They do not simulate an OS process kill or multi-process contention, and have not run. M-03 remains PARTIAL / TEST_DEFINED_NOT_RUN.

### M-06 — fusion_live historical schema migration

- Source-confirmed: `fusion_live.ensure_schema` previously ran `executescript(SCHEMA)` and then performed several ALTER/backfill/index operations without one encompassing explicit transaction. The version-scoped open-position index upgrade used DROP then CREATE; a failure between those operations could leave the old index absent.
- Changed initialization to start `BEGIN IMMEDIATE` inside the executescript itself (because Python sqlite3 executescript commits any transaction already open before running the script), then perform schema creation, introspection, ALTERs, backfill and index replacement in that same transaction. Any exception rolls the migration back. BEGIN IMMEDIATE also serializes concurrent startup migrations.
- Added tests for upgrading the legacy index, repeat initialization, and forced failure of index recreation proving the previous index survives rollback.
- Commits: implementation `c94963ac2bd21a22de74e5430eaae2946de08ff0`; newline correction `ac8c4770465a2e7ecd186ab9e548cde2728d52b9`; tests `e771ff275d7983011c0ab71bd3cf0c33c7c3f18b`.
- The migration remains introspection-driven; no dedicated schema-version ledger is currently present in this module. Do not infer that every deployed historical database shape has been exercised. Tests are defined, not run. M-06 remains PARTIAL / TEST_DEFINED_NOT_RUN.

### M-01 — point-in-time context failure taxonomy

- Added typed builder errors for unavailable/stale historical market inputs and point-in-time contract violations.
- The builder now treats only a genuinely absent legacy `market_tick` or `bond_profile_history` table as an optional-source fallback. Other SQLite OperationalErrors (including schema mismatch, lock and I/O errors) propagate to the service instead of being silently treated as missing tables.
- The run service persists distinct codes: `V1_CONTEXT_DATABASE_ERROR`, `V1_CONTEXT_ENVIRONMENT_ERROR`, `V1_CONTEXT_MARKET_DATA_ERROR`, `V1_CONTEXT_CONTRACT_ERROR`, and `V1_CONTEXT_UNEXPECTED_ERROR`. Raw SQLite/OS exception strings are not persisted; bounded domain messages are retained for market-data/contract failures. All categories remain failed/closed and do not continue to the runner.
- Tests cover each category, sensitive path/message redaction, absent historical mapping, malformed existing market_tick schema and naive timestamps.
- Commits: builder taxonomy `288b9ca9691d367dfa9746627c7906f5f918cda5`; service taxonomy `b97608ce5deaac905ed9146154c8efac450c2fe8`; service tests `1f8363259a4e73aec4410332300382daf4feac70`; builder timestamp classification `15ee69e845f3783f47c80d1003ed82c7a88b21f2`; builder tests `104aa65421cad0c77857c0cb4d8e2265018d4d70`.
- Existing synthetic service tests still do not prove a successful run against the actual V1 market database. M-01 remains PARTIAL / TEST_DEFINED_NOT_RUN.

### M-07 — strict parity evidence validation and scope boundary

- The parity frame adapter previously sorted and silently dropped duplicate Bar timestamps. It now rejects duplicate timestamps rather than choosing one potentially conflicting row. It also rejects record/payload symbol, timestamp or timeframe disagreement, non-finite OHLCV and invalid OHLC ranges.
- Added regression definitions for duplicate timestamps, symbol identity mismatch and non-finite OHLCV.
- Commits: implementation `7f5f69e4fc246977c6701e80d2febdcb7074a8b7`; tests `190d04ea48c6aa94a1546d88e1dd7836179cba27`.
- The current `ReviewParityRunner` compares V1 review calculators with V2 migrated review calculators using the same V1 replay trades/events and persisted V2 market frames. Its own report explicitly labels this metric migration parity, not V2-native decision/return parity. The separate V2-native ReviewReport carries FIFO lots and MFE/MAE only when complete run-scoped bars exist. These are distinct acceptance dimensions and must not be conflated.
- Current parity service tests use a fake runner for service wiring; the direct calculator parity tests and native review tests use synthetic fixtures. Real persisted run parity and real market-data MFE/MAE remain unproven. M-07 remains PARTIAL / TEST_DEFINED_NOT_RUN.

### CI evidence after this follow-up

- Main head: `190d04ea48c6aa94a1546d88e1dd7836179cba27`.
- Actions run #2973 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49219394226)) failed before runner allocation. Both backend and frontend jobs have `runner_id=0`, empty `runner_name`, and `steps=[]`. No pytest, typecheck or build command ran. This is runner provisioning failure, not a test result.
- No test in this follow-up is marked passed or accepted. M-14 remains BLOCKED.

### M-03 supplemental race and reserved-cash coverage (2026-12-14)

- A further source audit found a stale-snapshot reporting race in `process_pending_orders`: it re-read the order under `BEGIN IMMEDIATE` and correctly avoided changing a terminal order, but unconditionally appended an `expired` outcome even when a concurrent worker had already filled or cancelled it. The transaction now uses a compare-state UPDATE and reports the persisted terminal status when expiry did not win.
- Added a deterministic race test in which a second worker fully fills the order after the first worker has loaded its pending snapshot; the expiry worker must report `filled` and must not append `ORDER_EXPIRED`.
- Added partial BUY fill then cancel/expire tests proving only the remaining reservation is released, the 40-unit partial fill/position remains, account cash reconciles, and repeated same-intent cancellation does not release funds twice.
- Commits: race fix `341bbcab32988a01b9c6dd1a88f2b56a76e9ee15`; race test `52862d3b200a019e901c2f78d51c90d6806c9c32`; partial BUY reservation tests `68187fc9db9c5cc80a83e93e81d1bca0e5d1432d`.
- These tests remain TEST_DEFINED_NOT_RUN. Process-kill recovery and multi-process stress remain outstanding.

### CI evidence after M-03 supplemental commits

- Latest main head: `fcc2a1f22b91c876acef0b54e7ca99da6001aa11`.
- Actions run #2978 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49219639694)) again failed before runner allocation. Backend and frontend jobs both show `runner_id=0`, empty `runner_name`, and `steps=[]`. No pytest, typecheck or build command executed. M-14 remains BLOCKED.

## Further continuation — FIFO MFE/MAE and process recovery (2026-12-14)

### M-07 — multi-symbol market-bar chronology

- Source audit found that the FIFO reconstruction sorted all run-scoped market bars and required globally unique timestamps. That is invalid for a multi-bond run because different symbols naturally have a Bar at the same market time.
- Changed the invariant to require a non-empty symbol and strictly increasing timestamps per symbol. Equal timestamps across different symbols are valid; duplicate timestamps for the same symbol remain rejected.
- Also reject duplicate `fill_id` values in the immutable input stream instead of counting the same fill twice.
- Commits: implementation `c45ac891e0623ca92c5bf5a5d4cd9f484dc30c76`; tests `207fe3ee59f3bbaaa60652ec8c9a8e2fc7a8baeb`.
- Tests cover two symbols sharing timestamps and calculating independent MFE/MAE, duplicate timestamps within one symbol, and duplicate fill IDs. TEST_DEFINED_NOT_RUN.

### M-03 — subprocess termination before fill commit

- Added a file-backed SQLite subprocess regression. A child process performs a SELL fill transaction and is terminated immediately before inserting the `FILL_APPLIED` event/commit boundary. A fresh parent connection verifies SQLite recovery leaves no fill row, position/order/account mutation, or fill event.
- This supplements the injected SQL failure rollback test. It is a process-recovery test definition only; it has not executed in CI or a local runtime.
- Commit: `6067ddbe9bd5235248ffea0a7b6fa1b6d624ba7f`.
- Multi-process stress and termination during/after commit remain outstanding. M-03 remains PARTIAL / TEST_DEFINED_NOT_RUN.

### CI evidence after this continuation

- Main head: `6067ddbe9bd5235248ffea0a7b6fa1b6d624ba7f`.
- Actions run #2982 ([run](https://github.com/laodongAI/stock_analyze/actions/runs/49220109013)) failed before runner allocation. Both backend and frontend jobs have `runner_id=0`, empty `runner_name`, and `steps=[]`; no test/build step executed. M-14 remains BLOCKED.

### M-07 supplemental — native V2 review evidence integrity

- The native review context builder previously preferred the record-level symbol/timeframe/timestamp when both record and payload supplied values, without rejecting disagreement. It also treated non-finite OHLCV and impossible high/low ranges as structurally valid if the field types were numeric.
- It now rejects record/payload symbol, timeframe and timestamp drift, requires payload timestamp to match the closed-bar `as_of`, and validates finite OHLCV plus high/low/volume relationships whenever a market bar claims `complete=true`.
- Commits: implementation `6809f77d0c58b032794332abd208e9dcb92cae9f`; tests `4c55f4a562baed982a5dabf934fdcc8cdba9aabf`.
- Regression tests cover record/payload symbol mismatch and invalid complete OHLCV. TEST_DEFINED_NOT_RUN.


## Ordered follow-up implementation — M-03 / M-07 / M-01 / M-06 (2026-12-14)

This follow-up records source changes and test definitions only. No pytest, Windows subprocess stress, real V1 database backtest, or real production-run parity report has been executed in this environment. No migration is accepted.

### M-03 — ledger atomicity and reconciliation

- Added `stock_analysis/strategy_run_ledger_audit.py` and routed restart-safety checks through it. The audit is read-only and recomputes cash flow, active BUY reservations, per-order fill totals, weighted-average cost, remaining entry fees, realized PnL, position state, and one-to-one `FILL_APPLIED` event coverage.
- Added tests for balanced ledgers, cost/PnL drift, missing fill events, eight-process fill-versus-cancel races, and process termination immediately after a committed fill.
- Existing pre-event-insert process termination test covers a transaction that has changed fill/position/order/account rows but has not yet appended the fill event; the new post-commit test verifies a fully committed transaction survives immediate process exit.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. The audit is intentionally fail-closed and has not been validated against a production ledger snapshot. The fill/cancel/expire permutation matrix and repeated stress runs remain open.

### M-07 — real run evidence and FIFO reconstruction

- Confirmed the V2 persisted fill adapter path: `BacktestRunner` reads `paper_fills` joined to `paper_orders`, where order rows supply symbol, side, run_id and snapshot_id. Added a persisted monotonic `execution_sequence` under `BEGIN IMMEDIATE`; historical fills retain NULL sequence rather than inventing historical execution order.
- FIFO reconstruction now uses the persisted sequence for same-symbol, same-timestamp fills and rejects ambiguous historical ties. It also rejects `market_bars_complete=True` with an empty market-bar set. Both closed trade lots and open lots now carry run_id, snapshot_id and timeframe.
- Native review requires exact run/snapshot/timeframe identity for closed trades and open lots, validates finite per-trade MFE/MAE values, requires each excursion_bar_count to fit within the same run's market-bar coverage, and rejects per-trade coverage claims that contradict the run-level completeness flag/count. It also requires all four immutable strategy bindings (selection/buy/sell/risk) to include content hashes.
- V1/V2 parity now verifies each decision payload's run/snapshot and canonical payload hash. The persisted parity report is bound to the actual same-run/snapshot V2 trade reconstruction hash and summary; the API loads the immutable original backtest report rather than accepting caller-supplied trade data.
- Important scope boundary: the current `ReviewParityRunner` still compares the V1 oracle and V2 metric calculators on a shared V1 replay trade/event input over the persisted V2 market frames. The attached V2 native trade reconstruction is execution context, not a claim that V1 and V2 strategy decisions, fills, or returns are equivalent. Any unexplained strategy/return difference remains open.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN; RUNTIME_NOT_DEMONSTRATED.

### M-01 — context-builder diagnostics

- Added a typed historical risk-resolver failure category.
- Unclassified exceptions now persist a correlation diagnostic ID, phase, exception type/module, sanitized stack frames (basename/function/line only), and a deterministic stack fingerprint. The API/database result does not persist raw exception text or host paths.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. A real V1 database OOS run and its risk-review/approval evidence remain required.

### M-06 — historical schema and worker startup

- Added a legacy-schema fixture covering missing fusion position/order/manual-order columns and old position uniqueness index; it verifies row preservation and forward migration.
- Added spawn-based multi-worker startup tests for V1 run-ledger signal_id migration, fusion_live schema initialization, and V2 paper-account migration.
- V2 paper-account migration now adds a durable execution_sequence to existing paper_fills (historical rows remain NULL) and serializes migration inspection/ALTER/index creation under `BEGIN IMMEDIATE`.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. Existing deployed database snapshots, Windows spawn behavior, and multi-worker startup still require execution evidence.


### Latest revision lookup for this follow-up

- Latest implementation commit in this ordered follow-up: `12010ec4a4c9a0222a86bdd0566e36909319785b`.
- Acceptance-matrix update: `593e0761945cac321a23e75c71286feb5b00c50b`.
- GitHub workflow-run lookup for the inspected implementation commits returned no workflow-run records. This is not test execution evidence and does not supersede the earlier recorded runner-allocation failures. All added tests remain TEST_DEFINED_NOT_RUN.


- Additional M-03 ledger audit coverage now includes equity snapshot arithmetic and orphan fills without parent orders/positions. These tests are still TEST_DEFINED_NOT_RUN.
- Additional M-07 hardening now validates the original immutable backtest report's run/snapshot before attaching its trade reconstruction to parity; persisted fills are queried with an explicit run_id filter. The same_input claim remains scoped to the V1 replay inputs consumed by the two metric calculators, not to V1/V2 strategy execution equivalence.
- Latest M-03/M-07/M-01/M-06 implementation revision: `12010ec4a4c9a0222a86bdd0566e36909319785b`. Workflow lookup for this revision has not yet produced test-run evidence.

- Final test-contract cleanup after the previous matrix edit: `trade_reconstructor` validates duplicate fill IDs before same-timestamp sequence requirements; execution schema tests now assert delegation to the V1 ledger's single schema owner. Latest implementation commit: `12010ec4a4c9a0222a86bdd0566e36909319785b`. Still TEST_DEFINED_NOT_RUN.

- Parity API now validates both run_id and snapshot_id on the immutable original backtest report before using its V2 trade reconstruction. Latest implementation commit: `12010ec4a4c9a0222a86bdd0566e36909319785b`. Tests remain TEST_DEFINED_NOT_RUN.


### M-07 closed-trade excursion identity hardening (latest)

- Added `timeframe` to every reconstructed closed FIFO trade lot; the native review builder now rejects closed lots whose timeframe differs from the decision evidence timeframe.
- Native review validates MFE/MAE values are finite numeric values, validates `excursion_bar_count` against the run-scoped market-bar count, and requires per-trade excursion coverage to agree with run-level market coverage. A trade cannot claim excursion metrics without corresponding bars.
- Added tests for timeframe drift, NaN excursion values, coverage-claim drift, and run/snapshot/timeframe persistence in FIFO output. These are test definitions only and remain TEST_DEFINED_NOT_RUN.
- Latest implementation commit: `b26bb190e46f61e0e8e16a2c2689172d20f2e766`.

- Further M-07 checks reconcile `summary.closed_trade_lots`, `summary.open_lots`, `summary.closed_quantity`, and `summary.open_quantity` against the actual FIFO closed/open lots; trade quantities must be positive integers. Per-trade MFE/MAE values must be finite and excursion bar counts cannot exceed run coverage. M-03 fill/cancel process race is now parameterized for five independent eight-worker rounds. Latest implementation commit: `b26bb190e46f61e0e8e16a2c2689172d20f2e766`. Tests remain TEST_DEFINED_NOT_RUN.


### CI allocation observation for the five-round M-03 stress test

- Push workflow run #3058 (`49229219844`) was created for implementation commit `09c2f30e84cbc8eef3b81b3bbbf2ab0f9e6d1f05` and ended in failure after approximately two seconds.
- Both backend and frontend jobs report `runner_id=0`, empty `runner_name`, and `steps=[]`; fetching job logs returned 404 BlobNotFound. Therefore neither pytest nor frontend typecheck/build started. This is runner allocation/provisioning failure evidence, not a code test failure and not a pass.
- Latest implementation commit after that CI attempt: `b26bb190e46f61e0e8e16a2c2689172d20f2e766`; latest matrix commit will be recorded by this update. All new tests remain TEST_DEFINED_NOT_RUN.

- Parity API now additionally requires the immutable backtest report hash to equal the `report_hash` persisted in the same backtest run's terminal result, in addition to matching run_id and snapshot_id. This closes the final report-to-run content binding. Implementation commit: `58082afb1502328802822cb3483ffb07bf7720ff`. Test status remains TEST_DEFINED_NOT_RUN.

- The subsequent push run #3061 (`49229404228`) for `58082afb1502328802822cb3483ffb07bf7720ff` has the same provisioning failure: both jobs have `runner_id=0`, empty runner name and no steps. No backend or frontend test process started. The report-hash binding change is source-only until executable evidence is available.

- M-03 audit now also fails closed rather than raising on malformed persisted account/order/position numeric values; added a regression test for corrupt filled quantity and position average price. This is test-defined only. Latest implementation commit: `4c84c96f1888a4f456cdfcd91b4034c080e38d59`.

- CI run #3065 (`49229585268`, implementation `4c84c96f1888a4f456cdfcd91b4034c080e38d59`) and #3066 (`49229612830`, matrix `672d221d32f5762741012735edc70faa55beecec`) both failed before job steps: backend and frontend jobs report `runner_id=0`, blank runner name, and no steps. No tests or builds ran. This continues to be an infrastructure allocation blocker.

- Native review now requires MFE and MAE to be present as a pair; when excursion bars exist, both finite metrics and both timestamps must exist, while zero excursion bars must not carry invented values. Added a partial-pair regression test. Latest implementation commit: `1df64dc2c1d93c1edaf5369f465060b559409076`. Test status remains TEST_DEFINED_NOT_RUN.

- CI run #3069 (`49229760961`) for implementation `1df64dc2c1d93c1edaf5369f465060b559409076` again ended before any step: backend and frontend jobs both have `runner_id=0`, blank runner name and `steps=[]`. No test process ran.


### M-03 pre-commit crash-hook correction

- A source-level reinspection found the subprocess crash hook matched `INSERT INTO strategy_run_ledger_event`, while the actual ledger statement is `INSERT OR IGNORE INTO ...`. The old hook therefore did not prove the intended pre-event transaction boundary. Corrected the hook to match the actual parameter-expanded `INSERT OR IGNORE` statement and the `FILL_APPLIED` value; the test also asserts the child exit code is the injected crash code and that all fill/position/order/account/event rows roll back after reopening.
- This is a correction to the earlier test claim, not runtime evidence. The subprocess test remains TEST_DEFINED_NOT_RUN.
- Latest implementation commit: `224c4eca70bd8b2d0cc051157cf8d7d863e6cb40`.

- CI run #3072 (`49229879672`) for the crash-hook correction also failed before execution: both jobs have `runner_id=0`, blank runner name and no steps. The corrected subprocess test has not run.

## Ordered continuation — M-03 / M-01 follow-up (2026-12-14, latest)

### M-03 — cancel/expire race result assertions

- Tightened the five-round, four-worker cancel/expire race test. It now checks each worker outcome against the winning terminal state, allows ValueError only for a cancel worker that loses to an already-expired order, verifies expiry workers observe a concurrent cancellation instead of claiming expiry, and checks the terminal event type matches the persisted order state.
- Implementation/test definition commit: 5ef0c326099bd05f25e905d00c6016f49502e901.
- Status remains TEST_DEFINED_NOT_RUN; the test is not considered accepted until executed.

### M-01 — provider and preflight anomaly-source classification

- Found that V1BondFeatureProvider.build caught SQLite OperationalError and JSON decode errors for profile/event/tick reads, then substituted empty data. That could turn database/schema failures or malformed history into an ordinary degraded feature result.
- Removed those silent fallbacks. SQLite errors now propagate to the service's database-error classifier; malformed profile JSON/object structure and malformed history timestamps propagate as data-quality errors, which the context builder classifies fail-closed.
- Added provider test definitions for malformed profile JSON, profile/event/tick timestamps and a missing market_tick table. Commits: 042500733666bdbc52e4cdee850fe2ee15e15d78, 145d9b1b56fdd54b9a16376326e663aef14793f7, 71cef452714a03f75d373299c77bb1952428d1ef.
- Found preflight _history_count_as_of silently skipped invalid historical timestamps. It now emits an explicit INVALID_HISTORY_TIMESTAMP:<table> blocker instead of treating corrupt history as absent; added profile/event timestamp tests. Commits: 91ae42a20fab9b37d17616ea8244a3fac5ebe653, 5d235ef58750a19547a621ecf3b98105a7797a33.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. Real historical database validation remains outstanding.

### Local test evidence supplied in the project conversation

- The uploaded PowerShell transcript records a selected pytest run at local commit fc78a67b with 8 failures. They included: composed V1 feature validity degraded; a backtest event-order assertion; two OOS approval fixtures rejected by stricter provenance checks; an invalid negative-minute fixture; missing HORIZON_BARS in review calculations (three failures).
- Subsequent mainline source/test revisions include an event-order assertion aligned with the persisted event order, valid timedelta-based negative-time construction, OOS fixture provenance, and the HORIZON_BARS = 12 constant. This does not establish that the earlier suite now passes; no rerun against current main has been recorded. The composed V1 feature-provider validity failure remains specifically unverified and must be included in the next executable test pass.
- The transcript's later pull reached commit d811936c; do not treat the earlier fc78a67b failure list as a test result for current main.

### CI allocation evidence

- Push run #3107 (49234383357) for commit 5d235ef58750a19547a621ecf3b98105a7797a33 ended before job execution. Both backend and frontend jobs have runner_id=0, empty runner_name, and steps=[]. No pytest, typecheck or build command ran.
- M-14 remains BLOCKED. All newly added tests remain TEST_DEFINED_NOT_RUN; no migration or parity item is accepted.

## Ordered continuation — second audit pass (2026-12-14)

### M-03 — fill/cancel/expire ordering and crash recovery

- Fixed the expiry race worker: when production correctly skips an already-terminal order, the worker now reads persisted state rather than indexing an empty outcomes list. Commit: 473f9e86afb6306295cdb68150e13dd050a7410d.
- Added five-round, eight-process fill/expire race coverage. It checks the terminal winner, duplicate/losing fill results, one terminal transition event, fill count, and full ledger audit. Commits: 36112ab5f0a351cb8d60a7d30c3b8a4bc9223c49, 8292294008da019bf0a9649211af6fa674b7d18c.
- Added a six-cell process-death matrix for cancel/expire at three boundaries: after terminal order update, after terminal event insert but before COMMIT, and immediately after COMMIT. It checks order state, event count, reserved cash release, and post-restart audit. Commits: b377afb80f6afd1df2e50c86ee37959a1689d06f, f4473c429e88337c62a55277c039db0662e9d2d6, 2796e6a82bc700634d76c1e8d05b18633575f1bd, 5ca46f7f34fe8c67d85b3c80200237043d42d119.
- These are test definitions only. Existing fill/cancel race and fill commit recovery tests also remain unexecuted on current main. Status: TEST_DEFINED_NOT_RUN.

### M-07 — FIFO and excursion evidence mapping

- FIFO reconstruction now rejects fills and market bars later than the run's explicit as_of_timestamp. Added both boundary tests. Commits: 17408bd1a652d3803e929aad3972a15476176ab1, 06d0a48c459f36be5dc81ae3774db1297053c005.
- Native Review now compares each closed lot's excursion_bar_count with the exact number of same-symbol run market bars strictly between entry_at and exit_at. Added a regression test for a claimed zero-bar excursion when an actual in-window bar exists. Commits: 446cebe5b333e7c5e82a9640ba738d7c80eae7a1, 971d0a2bf86096437ccfc042aa6496d1a5ae22df, ff2762687fbf5e08ae3fbcb1b4f9f43a78c689cc.
- Remaining M-07 gap: the production report still needs a real persisted run's full fill/order/FIFO reconciliation and human-readable per-lot variance explanations. The current endpoint e2e uses controlled historical inputs. Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN; REAL_RUN_REVIEW_NOT_DONE.

### M-01 — execution constraint provider anomaly classification

- V1ExecutionConstraintProvider no longer converts every SQLite OperationalError into a missing-table response. Only genuinely absent optional event history returns a fail-closed constraint; other SQLite errors propagate to the context builder's database classifier.
- Malformed/non-object historical profile JSON now raises a data-quality error instead of becoming an empty profile. Added tests for malformed profile JSON and an unrelated missing daily_bar schema error. Commits: 5f80988d8acb9b400b7839189fea08fb3e1a6e32, 6fa73b84ce8ddf21e39113b399ffd4385093944e.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. Feature Provider, market adapter, execution constraint and risk resolver tests still require a single executable full pass.

### M-06 — schema owner and atomic migration boundary

- V1 run ledger now starts BEGIN IMMEDIATE inside the schema script so base DDL, signal_id ALTER, and indexes are one transaction; failures roll back the base DDL as well. Added a duplicate legacy signal_id index failure rollback test. Commits: 4000cc303dd8c7184ed5ab6497ec96487b29a95b, 18165002ac025a9caf5fddc8825ec3b5c92e94e6, a25d5ac658fea024617d291c371c06657a5cae77.
- Strategy asset/version repository now runs base DDL and legacy parent_version migration under one BEGIN IMMEDIATE transaction. Added six-worker legacy migration coverage. Commits: 851fb24ee14c009f61cd78f88f617341dba57400, 4ba66727a4c651c4805f8377bdd4cda7a82a319c.
- Reviewed the other V2 repository initializers: suite, backtest run, backtest job, monitor pool, backtest report, and review report currently have idempotent base DDL but no corresponding ALTER migration in their initializer. They remain schema owners for their respective tables; no duplicated V2 paper-account DDL was found outside paper_account_repository.
- Real historical DB copy remains unavailable. No migration/rollback/repeated-init/multi-worker claim against the user's actual historical store.db or strategy_v2.db is accepted.

### CI evidence

- Latest push run #3128 (`49235606546`) for `5ca46f7f34fe8c67d85b3c80200237043d42d119`: backend and frontend jobs both failed before execution with `runner_id=0`, empty runner name, and zero steps. No test/typecheck/build command ran. M-14 remains BLOCKED.
- All newly added tests remain TEST_DEFINED_NOT_RUN. No migration, parity, or real-run review item is marked complete.



## Ordered continuation — crash recovery, native MFE/MAE, anomaly and schema audit (2026-12-14)

This section records source changes and test definitions only. No tests in this continuation have been executed in the current environment. Do not upgrade any item to ACCEPTED based on these commits.

### M-03 — partial BUY fill interrupted at transaction boundaries, then cancel/expire

- Extended the SQLite process-death injection worker to exercise a partially filled BUY with an initial 10,000 cash reservation and a 40/100 fill. The new matrix terminates the worker (a) immediately after inserting the fill row, (b) after inserting the `FILL_APPLIED` event but before COMMIT, and (c) immediately after COMMIT; each boundary is followed by both cancel and expiry recovery paths.
- Expected post-restart invariants are explicit: pre-COMMIT deaths roll back fill, position, order, account and event together; post-COMMIT death retains exactly one fill and one fill event, leaves 6,000 reserved for the unfilled 60 units, and a same-ID replay is a no-op. Subsequent cancel/expiry releases only the remaining 6,000, emits one terminal event, leaves frozen cash at zero, and must pass the read-only ledger audit.
- Test definition: `tests/test_strategy_run_ledger_audit.py::test_partial_buy_fill_crash_recovery_preserves_remaining_reservation_and_idempotency` (six parameter combinations). Commit: `af81b1a3bcf92c13ec50d740ac50d639230b0503`.
- Status: TEST_DEFINED_NOT_RUN. In particular, the subprocess SQL hooks, expiry worker behavior after partial fill, exact cash assertions and audit outcome still require execution.

### M-07 — recompute excursion metrics from persisted OHLC, not timestamps alone

- Native review now builds a same-run/symbol OHLC extrema index from the immutable decision evidence. For every closed lot with complete excursion coverage, it independently recomputes MFE/MAE from the high/low values strictly between entry and exit, using the lot's fee-inclusive entry price. It also checks that `mfe_at` and `mae_at` identify the actual first Bar attaining those extrema.
- Added a negative test proving a fabricated MFE percentage is rejected even when its timestamp exists in the correct run and holding interval; the valid fixture now uses hand-calculated OHLC-consistent values.
- Implementation: `65ba2b2d2f1e466542f1adf08ca698fd95f06b11`; tests: `4a8071299c1401afeb9a360b7ce4302e22213259`.
- Existing production review route already checks fill_id sets across report fills, persisted account fills and per-Bar evidence; it rebuilds FIFO lots from persisted fills and compares the full reconstruction payload with the immutable report. The new OHLC recomputation strengthens this path, but does not yet produce the requested human-readable per-lot difference explanation report. No real historical run was reviewed; status remains TEST_DEFINED_NOT_RUN and RUNTIME_NOT_DEMONSTRATED.

### M-01 — reject malformed risk-state values

- The context builder previously required the optional risk resolver result to be a Mapping but passed through arbitrary values. It now rejects empty/non-string keys, booleans, strings, NaN and infinity; accepted numeric values are normalized to finite floats. Resolver exceptions and database errors retain their distinct fail-closed paths.
- Added parameterized negative tests and a valid integer-to-float normalization test in `tests/strategy_v2/test_v1_backtest_context_builder.py`.
- Commits: `8dae5bfb457d47d35b2f4446ff0020db3f8d0db3`, `7eb5ae4ca0c001bae84cb1f8d4689d490be5f811`, `d5b8a6bfea5e9300c058e3721943775998565873`.
- Source audit note: IndicatorService validates completed-bar ordering, timezone, finite OHLCV and price ranges; the V1 SQLite adapter converts source rows without silently replacing malformed values; the feature provider aligns stock/bond relative-strength observations by exact bar timestamp. Remaining work includes broader adapter malformed-row/overflow fixtures and end-to-end confirmation that feature-level missing stock observations remain invalid for any strategy that requires stock linkage. Status: PARTIAL; tests TEST_DEFINED_NOT_RUN.

### M-06 — atomic initialization for remaining V2 repositories

- Added `backend/strategy_v2/infrastructure/sqlite_schema.py` with a DDL executor that acquires `BEGIN IMMEDIATE`, executes complete statements (including trigger bodies) individually, commits once, and rolls back the entire schema script on any failure. This avoids sqlite3 `executescript()`'s implicit transaction boundary.
- Migrated suite, backtest-run, backtest-job, monitor-pool, backtest-report and review-report repository initialization to the shared transaction helper. Their current initializers do not define ALTER migrations, but their base tables/indexes/triggers are now serialized and atomic. This does not establish compatibility with undocumented legacy columns; historical schema comparison remains open.
- Added rollback coverage (base table creation is undone when a later unique-index creation fails) and six-worker spawn initialization plus repeated initialization for all six repositories.
- Commits: helper `215e515e14f589338e61a38f1827aebe391bb469`; repository changes `a17572f84a04b3764c799bff84405743f68588c6`, `5492e4a3ed665965928e576bf4abd0a6735e49b1`, `1c44148115d75c4c2887fccfd33603f236afe85f`, `f6931e25335f78056a782732bfb63280987d4f08`, `9fa0fb05f82d8ea8768159184f76cfa8dfa9c0b0`, `d3ce703062d5ba0e01ee49c8dc3af686b398eff1`; tests `a0da863b524e16ab06b5106ca888e4edbcc91a43`.
- Status: SOURCE_CHANGED; TEST_DEFINED_NOT_RUN. The actual deployed `store.db` and `strategy_v2.db` copies are still required for historical compatibility/rollback acceptance.

### Execution evidence boundary

- All commits above are source changes or test definitions. No local pytest result, Windows spawn result, historical DB migration result, or real-run review artifact was produced by this continuation. The previously observed GitHub Actions runner-allocation failure remains an external blocker; do not report tests as passed until jobs have real runner identities, non-empty steps, logs and exit codes.


- CI follow-up for this continuation: push runs #3139 (49237282297), #3140 (49237416258), #3141 (49237529406) and #3143 (49237675120) all ended with failure. For the inspected jobs in #3141, GitHub returned `steps=[]` and `logs_url=null`; no backend/frontend command output is available. The other runs also returned failed jobs without step summaries in the inspected workflow-run payload. These are not pytest failures and not passes. M-14 remains BLOCKED; all newly added tests remain TEST_DEFINED_NOT_RUN.


## Continued audit — per-lot diagnostics and market-input validation (2026-12-14)

### M-07 — explain FIFO mismatches by fill lineage
- Added compare_round_trip_reconstructions to compare immutable report reconstruction against reconstruction from persisted fills and same-run market bars.
- Closed lots are keyed by trade_id and report entry_fill_id, exit_fill_id, code, quantity and every differing field; open lots are keyed by entry_fill_id. Summary and run/snapshot/timeframe/market-coverage fields are compared separately.
- The production review endpoint now returns the first 200 field-level differences in its conflict detail rather than a single generic FIFO mismatch string.
- Added a test covering changed exit fill ID, PnL, and remaining open-lot quantity.
- Commits: implementation 69bca9098a664146a80ba4567afbec594fd23889; route b02fa5b6323414689c7d89180c734213e9297b00; test b36b441233af67c1f6c5a33aeb7b42d2c256341d.
- The route already compares report fills, account-ledger fills, decision-evidence fills, orders, and a FIFO reconstruction rebuilt from persisted account fills. Real historical run evidence is still absent. Status: TEST_DEFINED_NOT_RUN / RUNTIME_NOT_DEMONSTRATED.

### M-01 — positive price contract at indicator and adapter boundaries
- IndicatorService now rejects zero or negative OHLC prices for both bond and aligned stock bars; zero volume remains allowed, preserving the valid zero-current-volume case when the trusted rolling baseline is positive.
- V1SQLiteMarketDataAdapter now converts and validates every daily/minute OHLCV row before building Bars or computing source revision: numeric, finite, positive OHLC, internally consistent high/low, and non-negative volume.
- Native Review independently rejects non-positive OHLC prices in immutable decision evidence, even if a forged record marks the Bar complete.
- Added tests in test_indicator_service.py, test_v1_market_data_adapter.py and test_native_review.py for non-positive bond/stock prices, malformed OHLC range, non-finite daily values and forged review evidence.
- Commits: IndicatorService 92e6bba0e2af5bdec0368e2c750f9c9b2a012110, tests 6dc54dde6113203a14b3ca19def55da9a97ce329; adapter 568e0aac1869cf54a6671395bfeceaad30c7bfcb, tests 9a723fba8b9c9d94721007b348a09ff42d58845d; Native Review cb6454b416ca7bc5b272d5b2b3e1312e21f2c58, tests c2e6ccc61799b72bf160352f4a37c96212054d14.
- Status: SOURCE_CHANGED / TEST_DEFINED_NOT_RUN. Full indicator provider and adapter error taxonomy audit remains open.

### CI evidence for this continuation
- Push runs #3148 (49238442397), #3150 (49238510077), #3152 (49238567187) and #3154 (49238643157) all concluded failure.
- The returned backend/frontend job payloads have steps=null and logs_url=null; no command was started and no test output exists. Treat these as runner/provisioning failures, not code-test results.
- No tests in this section are accepted as passing. The local Windows test execution and historical V1/V2 DB-copy migration test remain outstanding.


### M-06 follow-up — populated-database preservation and repository-level rollback
- Expanded the six-repository initialization test to seed a pre-existing row in each repository's principal table before six concurrent spawn workers and a final repeated initialization. It asserts the sentinel row survives.
- Added a repository-level rollback test for each of the six actual initialize() paths. The test appends a deliberate duplicate-value unique-index failure after the repository DDL and asserts that the repository's own schema transaction leaves no partial tables. SuiteRepository's dependent StrategyRepository schema is initialized first and explicitly treated as the baseline.
- Test file: tests/strategy_v2/test_sqlite_schema_transactions.py. Commits: populated-database preservation e243548ad4b98b32e9afe1012ce294bb8cec3cc9; actual repository rollback 987ac13a7df1e091de7c3f046fd48a795d97a5e0; SuiteRepository dependency correction 09ca78ace3b30c1c1ae5a66cd60cf068c9c949bf.
- Scope boundary: these tests use the current schema with pre-existing rows, not an independently sourced historical schema dump. They verify preservation and transactional rollback of the current repository DDL, but do not prove that an undocumented older schema missing columns is migrated. Real store.db/strategy_v2.db copies and schema fingerprints are still required.
- Status: TEST_DEFINED_NOT_RUN / HISTORICAL_SCHEMA_COMPATIBILITY_NOT_DEMONSTRATED.

### Latest CI runner evidence
- Push run #3158 (49238856160) for 09ca78ace3b30c1c1ae5a66cd60cf068c9c949bf failed; both backend and frontend job payloads returned steps=null and logs_url=null. No test/build command ran. M-14 remains BLOCKED.


### M-01 follow-up — historical Tick value classification
- V1BondFeatureProvider now rejects malformed numeric Tick values instead of allowing NaN/Infinity or non-positive prices into downstream feature payloads. Bond price and mapped stock price must be positive; amount must be non-negative; premium and stock change must be finite when present. Missing optional stock/premium values remain missing rather than being fabricated.
- max_tick_age_seconds configuration now must be a finite, non-negative numeric value.
- Added a minimal SQLite-backed provider test matrix for zero bond price, negative amount, infinite premium, negative stock price, infinite stock change and invalid tick-age configuration.
- Commits: provider 618fba960b2315959b3ed3993f9e674d99626173; tests afce534d600bcbda70736a89dbc0312dc5985ac6, import fix cc129dd02de30b74ce95dd1956ee3feecfae626a and SQLite infinity fixture correction ecc6e2dd72761fa4c96dea33339b10085f50aca5.
- Status: SOURCE_CHANGED / TEST_DEFINED_NOT_RUN. This is not a substitute for full event-status parsing, historical tick freshness and real database replay acceptance.

### CI evidence
- Push run #3163 (49239062060) for ecc6e2dd72761fa4c96dea33339b10085f50aca5 returned backend and frontend jobs completed as failure with steps=null and logs_url=null. No test/build command ran; M-14 remains BLOCKED.


### M-06 follow-up — compare current schema DDL with audit baseline
- Compared the exact schema SQL bodies for all six remaining repositories on main against audit baseline commit 91606696c8e737b0e5d2cba4ee2ffa85c664dc1d. All six DDL bodies are byte-for-byte unchanged: suite_repository (4,759 chars), backtest_run_repository (2,566), backtest_job_repository (1,912), monitor_pool_repository (3,101), backtest_report_repository (786), review_report_repository (839).
- This confirms this continuation changed transaction boundaries, not the declared table/column/index/trigger schema for those six repositories. It does not prove compatibility with a production DB created before that baseline or with manually drifted schemas.
- Multi-worker test now also compares sqlite_master schema fingerprints before and after concurrent/repeated initialization, in addition to preserving the pre-existing sentinel row.
- Test commit: ababf64ee55dd7dddb64b6b20e62385a246e5e23. Status remains TEST_DEFINED_NOT_RUN; historical production DB compatibility remains RUNTIME_NOT_DEMONSTRATED.


### M-03 follow-up — terminal-transition crash after partial fill
- Added a second six-case crash matrix starting from a durable 40/100 BUY partial fill and 6,000 remaining frozen cash. It terminates the cancel or expiry worker after terminal status update, after terminal event insertion, or immediately after COMMIT.
- Pre-COMMIT interruption must leave the order partially_filled, preserve exactly 6,000 frozen cash and create no terminal event. Post-COMMIT interruption must retain the terminal status, release exactly 6,000 once, and preserve filled quantity 40. Restart retry then must be idempotent; the final audit checks zero frozen cash, one terminal event, released_cash=6,000 and balanced ledger.
- Test: tests/test_strategy_run_ledger_audit.py::test_partial_fill_terminal_crash_recovery_releases_remaining_reservation_once (six parameter combinations). Commit: 36d9faa7d0c48a59bc2ca7962cdd8e408712c2d2.
- Combined with the earlier six-case matrix that crashes inside the partial fill transaction and then recovers through cancel/expiry, this now defines 12 partial-fill crash/recovery combinations. All remain TEST_DEFINED_NOT_RUN until executed.


### M-03 CI evidence for the expanded partial-fill terminal matrix
- Push run #3167 (49239240502) for commit 36d9faa7d0c48a59bc2ca7962cdd8e408712c2d2 concluded failure. Both backend and frontend jobs returned steps=null and logs_url=null; no pytest/build command ran.
- The 12 partial-fill crash/recovery combinations remain TEST_DEFINED_NOT_RUN. M-14 remains BLOCKED.


## Continued audit — SQL-bound crash hooks, FIFO variance response and provider fail-closed rules (2026-12-14)

### M-03 — correct the partial-fill event crash injection point
- Source inspection found that `record_fill()` binds `FILL_APPLIED` as the fourth SQL parameter; the SQL text contains only placeholders. The prior `after_fill_event` test hook searched the SQL text for the literal token and therefore could never trigger at the intended boundary.
- Corrected the hook to inspect `parameters[3]` and require the actual bound event type to equal `FILL_APPLIED`. The fill-row hook still matches the actual `INSERT OR IGNORE INTO strategy_run_ledger_fill` statement.
- Commit: `cf8a13010caf3bea538d85e4a863a0f1a57b3fd1`.
- Direct source check confirms cancel and expiry event types are SQL literals (`ORDER_CANCELLED` / `ORDER_EXPIRED`), so those event hooks do match the current statements.
- Status: SOURCE_FIX_COMMITTED; crash matrix still TEST_DEFINED_NOT_RUN until executed. Further partial-fill fill-vs-cancel/expiry concurrent stress remains open.

### M-07 — machine-readable per-lot variance detail
- The production review path compares report fills with the same run's persisted paper-account fills by fill_id and full projection (order, symbol, side, timestamp, quantity, price, fee, run/snapshot and execution sequence). It also compares decision-evidence fills and rebuilds FIFO lots from persisted account fills; each closed lot carries entry_fill_id and exit_fill_id.
- Changed FIFO mismatch response from a flattened exception string to HTTP 409 structured detail containing message, returned difference count, truncation flag and field-level differences. The report is still returned as a conflict response; a separately persisted variance artifact and real historical-run demonstration remain open.
- Commit: `e7455ef2d5e1efde28ceb17fd9733a2fb304213e`.
- Status: SOURCE_CHANGED; route/API tests and real account-run mapping still TEST_DEFINED_NOT_RUN / RUNTIME_NOT_DEMONSTRATED.

### M-01 — strict event-status categories and tick-age configuration
- Redemption status classification now uses exact normalized categorical matches rather than substring matching. This prevents a value such as `not_triggered` from being misclassified as risk merely because it contains `triggered`; unknown/blank values remain invalid and degrade feature validity.
- Execution-constraint provider now rejects boolean, string, negative, NaN and infinite `max_tick_age_seconds` configuration. Previously NaN could bypass the stale-tick comparison because comparisons against NaN are false.
- Commits: provider validation `46e8a97b88a58ff721775805787eff0d98300586`; tests `3b5844b2fca507baf888ffee84fa2372c7b3a5eb`; exact event status `2dd069f05622287bba6bebef83147c4e3ea46c4a`; tests `351934914b94e9c43ea8aaaf14ee253aa9e2e9d9`.
- Status: SOURCE_CHANGED; tests TEST_DEFINED_NOT_RUN. Event raw_json provenance, unknown event schemas, missing stock-bar alignment and full risk-provider error taxonomy remain open.

### M-06 — historical database copy prerequisite
- Current-schema preservation, atomic rollback and concurrent initialization tests do not substitute for the user's actual historical database schema. No production copy of `data_cache/store.db` or `data_cache/strategy_v2.db` is available in this execution context.
- Required input: SQLite Backup API copies of both databases, preserving schema/indexes/FKs and migration-related rows. Until those copies are supplied, old-schema compatibility, rollback against real legacy DDL, repeated initialization and multi-worker migration acceptance remain NOT_DEMONSTRATED.

### Execution boundary
- Commits in this section are source changes/test definitions only. No pytest execution, local Windows spawn test, historical database migration, or real persisted run review was performed here. Do not mark any of these checks ACCEPTED.


### CI follow-up after the latest source changes
- Push run #3176 (`49241474703`) for matrix commit `65d253d29f1df1bc2b081f9c75d0d60c979022ce` failed before execution. Backend and frontend jobs both returned `runner_id=0`, empty runner name, and `steps=[]`; no pytest/typecheck/build command ran.
- Runs #3175 (`49241435116`), #3174 (`49241402712`), #3173 (`49241384909`) and #3172 (`49241369160`) for the preceding commits also failed. No code-test pass is inferred from these failures.
- M-14 remains BLOCKED; every test added or changed in this continuation remains TEST_DEFINED_NOT_RUN.
