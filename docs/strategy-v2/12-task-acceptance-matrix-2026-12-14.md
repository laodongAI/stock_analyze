# Strategy V2 — 12-task implementation and acceptance ledger

Date: 2026-12-14  
Branch: `main`  
Authority: Issue #19, “2026-12-14 实施审计与验收任务”

This ledger separates source implementation from executable acceptance. A committed test is not a passing test; a route or component is not an end-to-end workflow; a code-level parity harness is not evidence of parity on real historical data.

## Status vocabulary

- `SOURCE_COMMITTED`: implementation or test source exists on main.
- `TEST_NOT_RUN`: no valid test execution record is available.
- `BLOCKED_ENVIRONMENT`: an external execution dependency currently prevents verification.
- `BLOCKED_EVIDENCE`: required real historical data, account records or run evidence is unavailable.
- `IN_PROGRESS`: source audit/implementation is incomplete.
- `NOT_ACCEPTED`: acceptance criteria have not been met.

## Task matrix

| ID | Acceptance target | Current evidence / source map | Status | What remains before acceptance |
|---|---|---|---|---|
| T01 | Full backend pytest and frontend typecheck/build with auditable logs | `.github/workflows/ci.yml`; latest run #3447 `49275081297` | BLOCKED_ENVIRONMENT | Restore runner provisioning; require nonzero runner ID, executed steps, logs and test/build summaries. |
| T02 | Same-input V1/V2 review parity with explained per-item differences | `backend/strategy_v2/application/review_parity.py`, `review_parity_service.py`, `tests/strategy_v2/test_review_parity*.py` | SOURCE_COMMITTED / BLOCKED_EVIDENCE | Execute against one real historical run's same market, trade and event inputs; explain every divergence; retain original V1 report. |
| T03 | Risk pre-review → OOS → backtest/paper run end-to-end using a valid sample | `api/router.py` suite risk-review/approve/snapshot and backtest routes; `backtest_run_service.py` | BLOCKED_EVIDENCE | Need a real valid suite/version and market sample; prove immutable binding, risk evidence, OOS result, run ledger and account reconciliation. |
| T04 | Unified signal/decision/order-submit/fill/cancel timestamps | Run decision evidence, backtest run events, paper account order/fill/event repositories; `DetailView.vue` and `PaperLiveView.vue` | IN_PROGRESS | Define timestamp semantics and timezone; preserve all distinct event times; add one run timeline and test delayed/partial/cancel paths. |
| T05 | Capital/equity and drawdown curves with fee and calculation definitions | Backtest report contract/repository and `StrategyV2WorkbenchView.vue` | IN_PROGRESS | Audit stored report fields and formulas; add peak-to-trough drawdown series and explicit initial cash, realized/unrealized, fees, slippage and mark-price basis; add golden tests. |
| T06 | Requirement → code → API → page → test → runtime evidence traceability | This matrix; `docs/frontend/strategy-workbench-redesign-2026-12-14.md`; Issue #19 | IN_PROGRESS | Extend each row with exact line-level/API/test references and real run IDs/logs after acceptance. |
| T07 | Shared indicator contract and V1/V2 golden vectors | `review_calculators.py`, `review_signal_adapters.py`, indicator/node contracts and related tests | IN_PROGRESS | Catalogue formula, warm-up, timeframe, closed-bar, timezone, missing-value and price-adjustment semantics; add shared golden vectors without erasing historical semantic differences. |
| T08 | Six work-centre and legacy-route dependency audit | `docs/frontend/strategy-workbench-redesign-2026-12-14.md`; `App.vue`, router, Combination Center, Paper Live, V2 Workbench | IN_PROGRESS | Finish route-to-component/API dependency graph and user-flow acceptance; retain compatibility routes until usage and migration evidence supports retirement. |
| T09 | Node effectiveness statistics and market-regime segmentation | Strategy node catalog, evaluation evidence and review findings | NOT_ACCEPTED | Persist denominator/trigger count, hit/miss, filter lift, marginal return/drawdown and bull/range/bear/high-risk strata; prevent unsupported attribution. |
| T10 | Decision/order/fill/ledger idempotency and partial-fill state machine | `stock_analysis/strategy_run_ledger.py`, `strategy_run_ledger_audit.py`, `backend/strategy_v2/infrastructure/paper_account_repository.py`, M-03 tests | SOURCE_COMMITTED / TEST_NOT_RUN | Run concurrent fill/cancel/expiry stress and crash-boundary recovery; prove remaining reservation, event completeness and whole-ledger balance. |
| T11 | Runtime observability for data freshness, indicator delay, decision latency, queue, heartbeat/lease, fill ratio, DB lock and API latency | Existing health/metrics/operations code requires full audit | IN_PROGRESS | Define metrics and labels, add instrumentation and dashboards/alerts, then validate with controlled fault/load scenarios. |
| T12 | Schema ownership, duplicate implementation and migration/rollback governance | V1/V2 repository initialization tests; M-06 migration tests | BLOCKED_EVIDENCE / TEST_NOT_RUN | Use SQLite Backup API copies of actual `store.db` and `strategy_v2.db`; run legacy upgrade, rollback, repeated initialization and multiworker tests. No schema retirement before this passes. |

## Related audit streams

| Stream | Source state | Acceptance gap |
|---|---|---|
| M-03 execution ledger | SQL-bound `FILL_APPLIED` crash hook corrected to inspect bound parameters; concurrency/recovery tests are committed. | Execute the full suite; add/verify all fill-vs-cancel/expiry interleavings, partial reservation release, idempotent replay and complete event ledger balance. |
| M-07 trade review | V2 persisted account fills are compared by fill ID and projection; FIFO entry/exit fill IDs and structured HTTP 409 differences exist; V2 native review panel and exact-run replay are committed. | Reconcile against real external broker/EastMoney fills if available; run a real historical instance; verify MFE/MAE coverage and V1/V2 parity report. |
| M-01 data/risk providers | Exact redemption status parsing and finite nonnegative tick-age validation are committed with tests. | Audit raw JSON provenance, unknown statuses, stock mapping/bar alignment, null/invalid risk state and Provider failure taxonomy; execute tests. |
| M-06 migration | Initialization/rollback/repeat/multiworker tests exist for multiple repositories. | Actual historical database copies and execution evidence are missing. |

## Recent V2 native review and replay slice

- `POST/GET /api/v2/strategy/backtests/runs/{run_id}/review` are wired to the V2 workbench review panel.
- Structured FIFO HTTP 409 details are preserved by the shared HTTP client and rendered field-by-field.
- `GET /api/v2/strategy/backtests/runs/{run_id}/replay-kline` returns run/snapshot-bound persisted OHLCV, FIFO trade markers, MFE/MAE extrema and same-run indicator warm-up bars. It fails closed on incomplete manifests or identity mismatch and never falls back to live market data.
- API tests are committed in `tests/strategy_v2/test_backtest_run_replay_api.py`.
- All of this remains `TEST_NOT_RUN` until runner recovery and real run/browser acceptance.

## Latest CI evidence

Run #3447: https://github.com/laodongAI/stock_analyze/actions/runs/49275081297

Both jobs (Backend tests and Frontend typecheck/build) completed with failure and returned `steps=null`; job logs are unavailable. A failed-jobs rerun was also attempted and again completed without step records. No pytest, typecheck, or build command execution is evidenced. This is not a code-test failure and is not a passing result; runner provisioning/log retention remains unresolved. Earlier runs #3376, #3393, #3396 and #3420 had the same no-step outcome.

## Acceptance rule

No task is marked complete from source inspection alone. Each accepted row must carry:
1. immutable code commit and relevant API/schema version;
2. test command, environment, complete test summary and logs;
3. real run/snapshot/account IDs where applicable;
4. ledger/data reconciliation and failure-path evidence;
5. UI operation record or browser evidence for user-facing flows;
6. explicit unresolved limitations and rollback path.

No production trading execution, V1 retirement, risk-gate relaxation or destructive schema migration is authorized by this ledger.


## 2026-12-14 follow-up — exact-run replay hardening

- Hardened `GET /api/v2/strategy/backtests/runs/{run_id}/replay-kline` to normalize persisted Bar timestamps to UTC before ordering, duplicate-instant detection, range filtering, and FIFO marker matching.
- Added fail-closed validation for positive OHLC prices, OHLC high/low relationships, non-negative volume, timezone-aware FIFO entry/exit timestamps, and finite positive FIFO prices/finite returns.
- Added regression coverage for mixed-offset chronological ordering, impossible OHLC relationships, and duplicate instants represented by different offsets.
- Commits: `c79780f4dc9d58b3c5fe05f3360e7393c3fc0180`, `45078607faa8cc1bd79b8d286d3648089c9d2d82`, `78ab000e0e0614707061d9060d08a2d98cbc1cf7`.
- Evidence status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. GitHub source edits do not constitute execution. Browser replay and real-run evidence remain pending; no task is marked accepted by this change.


## 2026-12-14 follow-up — paper lifecycle and concurrency evidence source

- Paper ledger `FILL_RECORDED` events now retain the market execution Bar timestamp separately from the ledger event's wall-clock `created_at`; `ORDER_BAR_PROCESSED` events also retain the processed Bar timestamp. This prevents the UI/review layer from conflating market time with event persistence time.
- Added concurrent full-fill versus cancel and full-fill versus expiry race tests. The tests assert exactly one terminal outcome, no duplicate fill/event on replay, correct frozen-cash release, position projection, and full account reconciliation.
- Commits: `cd53daa6dc70c17ba62e310e5dd1b93bf24f1bed`, `27628eb8bf0ad4c96e3645629f4aa05f72ebaed2`, `6b09d41372a6e2addfbaea2de5a9d5320ffe8d5f`, `37b30b69c27777d21d399cae817de27466427af0`.
- Tests remain **TEST_NOT_RUN**. The latest observed GitHub jobs still report `runner_id=0`, empty runner name, and zero steps; local execution is unavailable in this session because the repository cannot be cloned from the network. These are source/test additions, not runtime acceptance.

- Additional M-03 source coverage: added partial-fill versus cancel/expiry races. The expected outcomes explicitly distinguish (a) partial fill commits first, then terminal action releases only the remaining reservation, from (b) cancel/expiry commits first and the fill is rejected. Both paths assert cash, frozen cash, position quantity, event cardinality, and full reconciliation. Commit: `0ccffd6969bad7dd42986a56dbcd39159f9804c2`. Execution is still pending; this is not a passing test result.


## 2026-12-14 follow-up — unified lifecycle timeline API

- Added `GET /api/v2/strategy/backtests/runs/{run_id}/timeline`, merging immutable run/decision events with paper-account ledger events for the exact run and snapshot.
- The timeline keeps market time distinct from server persistence time: decision/Bar events use `market_bar`; fills use `market_fill` while retaining `recorded_at`; order submission, cancellation, and expiry each have distinct event-time semantics; submitted orders also expose `signal_at` separately.
- Added an API regression test covering decision → order submission → fill → cancellation ordering and the separate signal, market, and ledger timestamps.
- Commits: `9e7cebb3e0e220d95dd2d0f0636bc5d4b7181fe5`, `3c171301231c641d1c2544702859e812905e7a7b`, `aa499f211dc217d275e517221f9ec6a3fda5ab7d`, `91320040ec551d6297c6a047dc4e904e6c7a1cfe`.
- Acceptance remains **SOURCE_COMMITTED / TEST_NOT_RUN** until backend tests and an actual persisted run are executed and inspected.


## 2026-12-14 follow-up — crash recovery and fill-boundary validation

- Added a subprocess crash test that exits after the fill row and immutable fill event have been inserted but before SQLite COMMIT. Reopening must show the entire fill transaction rolled back (cash, frozen cash, positions, order state, fills, events), then the same idempotency key can be retried successfully and the account reconciles.
- Corrected a missed field mapping: `FILL_RECORDED.payload.fill_timestamp` is now persisted from the execution Bar timestamp. The earlier test already asserted this field; the source implementation now satisfies that contract.
- Tightened the ledger boundary to reject boolean, fractional, zero, and negative fill quantities before opening the transaction.
- Added parameterized regression coverage for invalid fill quantities.
- Commits: `625ddb1cf277b033749b4d959780147b9d07f6e7`, `562561b3f0b2ec303b9e32fc163de6aca5164c16`, `83d0daaf1920dcbc2ad096fdf227652254600711`, `0c851f8b3017c4a1b4e429fc547b7be032c4710e`.
- Status: **SOURCE_COMMITTED / TEST_NOT_RUN**. No crash recovery behavior is accepted until the subprocess test is actually run.


## 2026-12-14 follow-up — full ledger event reconciliation

- `reconcile_account` now checks not only cash/frozen cash/position projections, but also immutable event completeness: exactly one account-opening event; exactly one matching fill event per persisted fill; no orphan fill events; exactly one order-submission event per order; terminal cancel/expiry event count consistent with order state; and processed-Bar event count consistent with `bars_waited`.
- Added a corruption test that removes a fill event after deliberately dropping the immutability trigger and verifies reconciliation reports `FILL_EVENT_COUNT_MISMATCH` despite balances otherwise matching.
- Added subprocess crash rollback/retry coverage and strict integer fill-quantity validation as recorded above.
- Commits: `89b19c9e7f8251cbdb2fd30d1542a9567462a33f`, `463237dc2808387841c325aeb10331971b8c8e97`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. The test suite has not executed; the event audit must be verified against actual ledger databases before acceptance.


## 2026-12-14 follow-up — EastMoney broker-deal evidence boundary and ledger payload audit

- Added `eastmoney_deal_adapter.py` as a conservative normalization boundary for EastMoney deal rows. It preserves broker deal/order IDs, explicit IANA timezone, side, quantity, price, amount, and only accepts an exact broker `order_no` → V2 run/snapshot/timeframe/strategy-version mapping.
- Missing order mapping and missing verified fee remain explicit blockers. The adapter does not insert external rows into `paper_fills`, does not fabricate a fee, and does not match by symbol/time proximity. Stable candidate IDs are scoped by broker account + trade date + broker deal number.
- Added adapter tests for exact mapping, missing provenance/fee, unknown sides, invalid quantities, duplicate/missing deal IDs, timezone, non-finite prices and cross-date broker deal-number reuse.
- Hardened `reconcile_account`: malformed/non-object event JSON is reported instead of crashing; account-opening payload/amount, order-submission payload, fill lineage, fill timestamp, fill quantity/side/amount and fee are checked against immutable rows.
- Added ledger-corruption tests for malformed JSON, opening amount, submission/fill payload and event amount.
- Commits: `558327ff8c3bddd7096861dcc63fa304a8304cf9`, `a7f85c32a918d32ebf4425bbc83d4d217da18981`, `48710bfd6aeec2b8560ef2b44682df59d05753a5`, `334d9da5d7a7b3f966149fd995ce67cc2a298666`, `9a53b02a963eaface0b69c731197803774b13457`, `b7126effe151d1d997b78366be404be7e44460b8`, `6e965a72907465d3473b9216b8f6c81c5f93674d`, `7ab0c61ede9c54940e66828b803fdf87ab4188b1`.
- Limitations: the EastMoney adapter is currently a tested-source candidate normalizer only; it is not yet connected to an account/order mapping registry, review API or frontend. External deals remain separate from V2 paper fills until a verified mapping and fee source exist.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. No tests have run in this environment; no real broker-to-V2 parity claim is made.


## 2026-12-14 follow-up — corruption-safe ledger numeric validation

- Extended M-03 reconciliation to treat malformed text/non-finite opening balances and ledger event amounts as explicit differences rather than raising during `float()` conversion or allowing NaN comparisons to pass.
- Added test cases for nonnumeric ACCOUNT_OPENED and FILL_RECORDED event amounts.
- Commits: `d7ebb1ffac5f2626eb004eded2de7310e255436c`, `25a813159fc06920c8d0bab17e436abbc466c900`, `e6c42c5a9a327cdc3c5e510c1f71fded16abb082`, `d606449512264e58b4f38f6d410bae913d4bbe53`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. Full ledger replay, corruption suite and existing-account compatibility still require execution.


## 2026-12-14 follow-up — durable EastMoney mapping, OCR sync and run-scoped FIFO parity

- Added `external_broker_order_mappings` and `external_broker_fills` as separate append-only evidence tables in the V2 database. Both mapping and raw OCR fill rows reject UPDATE/DELETE.
- Added a read-only V1 `em_deal` reader. It opens `store.db` in SQLite `mode=ro`, validates the existing OCR table contract, reads stable broker deal/order IDs and explicit fee evidence from the raw OCR payload when present, and never invokes V1 schema initialization or GUI automation.
- Added APIs to register an exact broker `order_no` → V2 `order_id` mapping, list V2 orders for a specific run, import OCR deals from the V1 database, list imported broker evidence (including unassigned/blocked rows), and produce a same-run external reconciliation report.
- Late mapping is supported without rewriting raw OCR evidence: the immutable mapping registry is joined at read time. A previously imported blocked deal can become accounting-eligible after its exact V2 order mapping is registered; replaying the same source deal remains idempotent. Conflicting source fields for the same broker deal identity are rejected.
- The reconciliation API compares per-V2-order fill count/quantity/weighted price/fees and reconstructs both broker and paper FIFO lots. It refuses FIFO if same-symbol broker fills share a second-level timestamp because no trustworthy intra-second execution order is available. Missing fees remain a hard blocker. Broker evidence is never inserted into `paper_fills`.
- Added a Trade Review tab for broker account identity, OCR sync, exact order mapping, evidence inbox, and field-level fill/FIFO differences.
- Commits: `b78dda3ae46901666154e4bec169d53c906c771a`, `a164fa54aeab18debfddb1d342948c2b0adff2a6`, `b6e96072ea624d4daf5d9c47a68f9760a03c23c4`, `863ea35c4d334f51a2dd2378a3aa1f629e2a069b`, `a8710225287675a86a5fd6c8f99f7672e63ed943`, `d109381b1b0476b92f47122fc84e32be6243703f`, `f38a0a49a674936b6cd982e2c8e7c2618426e34e`, `47f5603dc8bc39fe3b3b5ff0d9f65d9265732eae`, `2337e4e1ae83d8c4e162b71f1a323a25fb1e384e`, `55720606b21a33ac65d369aaa8cf5ae2626475be`.
- Tests added for mapping immutability, raw evidence idempotency, late binding, multi-process schema initialization, V1 read-only OCR import, API mapping/sync/reconciliation, and missing-fee blocking. Key test commits: `435b4cd99e45`, `3e2fc9f40d81`, `b6e96072ea62`, `dfbf997c2696`, `4dd284ec87dd`, `6f0ffa75ba86`, `7ea20ee87aaf`, `7efc81392140`.
- Limitations: the existing `em_deal` table does not guarantee fee data. Rows without explicit verified fees stay blocked until a fee source is added; no estimated or default fee is substituted. The new API and frontend are source-committed but not yet runtime-tested against the user's live `store.db` or broker account.

## 2026-12-14 follow-up — M-03 terminal audit, multi-partial FIFO and cross-process replay

- `reconcile_account` now verifies cancellation/expiry event payloads against the persisted order: order ID, symbol, side, terminal state, remaining quantity, event quantity, zero ledger amount and finite non-negative released cash (SELL must release zero cash). Orphan terminal events are reported.
- Added cancellation and expiry payload corruption tests, plus a successful idempotency replay from two independent Python processes after the first process commits a fill.
- Added a FIFO regression with two partial entry fills and two partial exit fills; it asserts the exact three entry-fill/exit-fill lot allocations and final ledger reconciliation.
- Commits: `1aa9a46f093c`, `400f43c021a4`, `a8dc1ce2f692`, `302925fbda65`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**.

## 2026-12-14 follow-up — frontend workbench separation

- Extracted the manual simulation account/order/fill workflow into `ManualPaperTradingPanel.vue` and the automatic strategy order/event evidence area into `PaperOrderLedgerPanel.vue`.
- Manual account/order/fill endpoints now load only when the manual workspace is selected and refresh on its own 10-second cadence. Automatic strategy polling no longer requests manual-account endpoints; manual actions refresh only manual data.
- Trade Review now embeds the broker reconciliation workspace; automatic strategy orders and manual simulation orders remain distinct.
- Commits: `dd3c2ceba61e`, `cdbeee1dc0aa`, `8e15819fbbd7`, `02c26abfe74e`, `c513e19687f1`, `31d283a9d1f7`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**; Vue typecheck, production build and browser operation are still pending.

## 2026-12-14 follow-up — M-01 indicator contracts and M-06 real-copy migration verifier

- `Bar` now rejects naive timestamps, non-finite/bool OHLCV values, non-positive OHLC, impossible high/low ranges and negative volume at construction.
- `IndicatorRequest` now freezes the bars tuple and volume provenance mapping, requires timezone-aware `as_of`, strict timestamp order/no duplicates, no future bars, a single optional unclosed final tail, and complete volume provenance metadata when supplied. The `daily` timeframe alias remains supported.
- Added a fixed 35-Bar MACD/KDJ/RSI/ATR/volume/MA/EMA golden vector with explicit expected values.
- Added `scripts/verify_strategy_v2_db_migrations.py`: uses SQLite Backup API to copy the real V2 DB, runs all V2 repository initializers concurrently against the copy, repeats initialization serially, and verifies integrity, foreign keys, original-table row counts and schema fingerprint stability. The source DB is never passed to a repository constructor. Added a PowerShell runbook.
- Added six-worker, repeat-init and row-preservation coverage for the new external broker evidence schema.
- Commits: `72b75721fb65`, `5586136194bf`, `53a539b86044`, `0195d606d762`, `c14b95b6118e`, `cbdc434de16b`, `41aa20aceac3`, `3e2fc9f40d81`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. The real `data_cache/strategy_v2.db` backup-copy verifier has not been run because the database is available only in the user's local Windows workspace.

## Latest CI environment evidence

Run #3329: https://github.com/laodongAI/stock_analyze/actions/runs/49264832361

Both backend and frontend jobs completed as failures before executing any step: `runner_id=0`, empty runner name, `steps=0`. This remains a runner provisioning failure, not a pytest, typecheck or build result.


## 2026-12-14 final follow-up — terminal reservation reconciliation and verifier regression

- M-03 terminal audit now compares the recorded `released_cash` against the remaining BUY reservation reconstructed from the persisted order's remaining quantity, limit price and fee rate; SELL terminal events must reconcile to zero released cash. Orphan order-submission, cancel and expiry events are all detected.
- Added explicit corruption coverage for a terminal event whose released-reservation amount is wrong.
- M-07 FIFO comparison now uses the trade reconstructor's actual `code` field when grouping closed lots (the reconstructor does not expose `symbol` on closed lots).
- M-01 timezone contracts also reject tzinfo objects that return no UTC offset.
- Added copy-first migration verifier unit tests proving Backup API copies preserve schema/rows, writes to the copy do not alter the source, and foreign-key violations are reported.
- Commits: `3d5ecdc631776ce196fafaae297e28ce3484e285`, `055712d22a32bfdd7a4f1d79d800197086c55c58`, `54b2fe2db44aadd8631dbea40fdafa196657d3d7`, `44cf71a86ef1a252a78a9996388761e95dd52ac3`, `72a99cf43ded318200346084191d1227f4df9137`, `0c3b53db6adf1b58644a3f5ed18ed5e6816ed6b5`.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**.

## Latest CI environment evidence

Run #3335: https://github.com/laodongAI/stock_analyze/actions/runs/49265185763

Backend and frontend jobs both completed before any step ran: `runner_id=0`, empty runner name, `steps=0`. No test, typecheck or build command executed.

## 2026-12-14 follow-up — index feature runtime wiring

- `V1StrategyFeatureProvider` already computed namespaced bond/stock/index/sector indicators, but the V2 historical context builder did not pass an index code. The V2 backtest path therefore could not consume those index features even though the provider supported them.
- `V1BacktestContextBuilder` now passes a configurable index code to the feature provider. Configuration precedence is per-run API argument, explicit constructor argument, then `STRATEGY_V2_MARKET_INDEX_CODE`, defaulting to the legacy rule engine's `399006` (创业板指).
- Feature snapshots now retain per-asset codes and source revisions; backtest provenance records the configured index code, index source revisions and observed index Bar timestamps. This allows later review to identify missing/stale index evidence rather than infer it from the bond feature hash.
- Added regression assertions to the feature-provider and context-builder test sources.
- Relevant commits: `cfbb612280b1a0a32a6636bb0ebeb0b1f7746e68`, `7417adfed5a0b799718526662442c736fbace2ca`, `3c914a08ba895e0dea570dc7052eaaba5602aafc`, `3acd5264c20d4d84a8ef4885d393112f758de986`, `74264ba3127ad116f54de0fc64210d1ee420ad23`, `1577bf8a9105abf5904134e7e23c9b20f6864175`, `d544ab48a95de2fc33b6a28aaa645a600994dbb8`, `d0cbf9cf92b290645c79c2c94e08c53be164ae4b`, `2e2a3d0476624b84a9f7155002d4310a20ed8d6e`, `800d4a13b52e3c28b1d9acd5acccad4279f8d637`, `5ac3b214728f2d2729fa6c518431e112bf15c5b6`, `5cd6ede862e57f79a005fa808a3400f120f37af2`, `2b89edbf70268f74effc3f1db7f96cccf82bc54c`, `e4f403863595afa8e31cb1cc03d92bb73e92ce9a`, `4c0a1575f29a45d535a958112293c9ff95bef92d`.
- The V2 backtest API now accepts `index_code` for both direct run and queued-job payloads; the run request persists that choice and the builder uses it for every point-in-time context. Regression coverage asserts service-to-builder propagation and persisted request evidence.
- The V2 workbench exposes the index code beside backtest account/cash/window settings and submits it through the typed API client; the settings grid was widened to fit the additional control.
- Status remains **SOURCE_COMMITTED / TEST_NOT_RUN**. This does not yet provide a persisted per-suite index binding/UI, sector-code historical mapping, live-paper runtime wiring, or real market-data proof.

## 2026-12-14 follow-up — native V2 migration contract foundation

- Added `backend/strategy_v2/application/v1_native_migration.py`: all six V1 presets are transformed into four typed native V2 contract documents (selection scoring, entry state machine, exit state machine, risk policy), preserving the complete V1 definition, source digest, individual source-rule values, and per-rule migration status.
- Selection contract explicitly carries top-10 target, V1 pool size, liquidity/history filters, factor weights, ranking/tie-break rules, and required candidate/score/exclusion/snapshot evidence. Buy/sell contracts retain phase, tranche, timing, and exit priority state-machine requirements. Risk contract preserves account limits and missing-data policy.
- Rule migration is deliberately conservative: `exact=0` until semantic parity is proven; stateful PRE/AT/POST, intraday-habit, panic-rebound and tranche rules are marked `unsupported`; other parameters are `different` because parameter preservation alone is not behavioral equivalence.
- Added `/api/v2/strategy/migrations/v1-presets/import-native`. It creates 24 immutable assets in the native `strategy_v2.db` repository, six native suites with exact four-type asset/version/hash bindings, and research-only snapshots. Repeated imports verify identical source metadata and bindings.
- Safety boundary: imported ASTs reference reserved feature `__v1_migration_contract_not_executable__`. It is registered for static typing but never supplied by the market feature provider. Runtime therefore blocks/returns UNKNOWN rather than treating preserved metadata as an executable strategy. No approval, paper enablement, or engine start is granted.
- Added `tests/strategy_v2/test_v1_native_migration.py` for contract preservation, mapping classification, 24-asset/six-suite creation, exact bindings, research-only snapshots and idempotency.
- Added strict `strategy_contracts.py` validation for selection/buy/sell/risk schema invariants; the importer validates every contract before persistence. Added `selection_scoring.py`, which applies V1-style cross-sectional percentile ranks (average rank for ties, missing factor rank 0) and weighted aggregation to raw factor values, records exclusions and factor evidence, then applies deterministic liquidity/symbol tie-breakers. V2 requires exactly ten eligible candidates and publishes no partial list when fewer than ten remain; the target-count/tie-break changes remain migration differences. Added `risk_policy.py` with fail-closed missing-state checks and a hard-loss exit that always permits risk reduction. Regression test sources cover these contracts and paths.
- Added `entry_exit_evaluators.py` for PRE/AT/POST-aware entry tranche decisions and prioritized exits (hard stop, forced time exit, index regime, KDJ/MACD/previous-low, max holding and take-profit). Each consumed feature must carry per-feature validity; snapshots must include source/revision/price basis/timeframe and timezone-aware point-in-time timestamps. PRE is explicitly blocked until a forming-15m feature contract exists, rather than approximated from a completed bar. Added fail-closed and emergency-exit test sources.
- Native asset version dependencies now persist contract-specific required features, timeframes and risk-state fields separately from the generic AST dependency closure; the dependency graph API returns both. The shared generic runtime explicitly returns `NATIVE_CONTRACT_EXECUTOR_UNAVAILABLE` for imported assets, before any expression can produce an accidental trade.
- Added `native_decision_pipeline.py` to orchestrate top-10 selection, risk pre-check, position-first exit evaluation and entry tranches as a pure decision service. It does not submit orders or mutate accounts and is not yet connected to the backtest/paper execution adapters.
- Status: **SOURCE_COMMITTED / TEST_NOT_RUN / EXECUTION_BLOCKED**. This establishes native persistence and truthful migration accounting; it does not complete specialized evaluators, strategy parity, selection ranking execution, or paper trading.


## 2026-12-14 follow-up — native multi-timeframe point-in-time feature assembly

- Added `backend/strategy_v2/application/multi_timeframe_features.py` with immutable source snapshot and explicit alias contracts. It assembles 5m/15m/30m/daily feature snapshots at one timezone-aware `as_of`, records per-feature asset/symbol/timeframe/source-revision/bar-time provenance, and carries each source feature's own validity, freshness and warm-up flags into the evaluator-facing alias.
- The assembler fails closed on missing required timeframes, duplicate asset/symbol/timeframe snapshots, timezone-naive timestamps, future bars, non-closed bars, inconsistent `as_of`, stale snapshots beyond configured limits, missing alias source fields, and ambiguous alias identity. It does not synthesize PRE/forming-bar values and does not calculate indicators itself.
- Added `tests/strategy_v2/test_multi_timeframe_features.py` for successful four-timeframe assembly, provenance, stale/missing/misaligned snapshots, forming-bar rejection, feature-quality propagation and explicit symbol binding.
- Source audit confirmed `V1StrategyFeatureProvider.build` still builds exactly one timeframe per call. The new assembler is a separate application layer and is **not yet wired** to the historical context builder, native alias catalog, backtest runner or paper runtime. The evaluator's V1-compatible keys (for example `j15l`, `c15_*`, `idx_regime15`) still need a reviewed, explicit source-feature mapping and derived-feature implementation. Do not treat this as multi-timeframe runtime integration.
- Commit sequence: `2607f492cd2fd2e1b292c8db4610568b9718aaa5`, `20b60d78f0e58da5354ef9d138b4e665a62d44ca`, `02bf328ba9648d7fe4b4f3fb6ad1a0b438bef10b`.
- CI push run #3451: https://github.com/laodongAI/stock_analyze/actions/runs/49277296723. Both jobs completed as failures with `steps=null` and no logs; no pytest/typecheck/build command execution is evidenced. Status remains **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_INTEGRATED**.

- Follow-up hardening: asset types are restricted to bond/stock/index/sector; `closed_bar` and assembly policy switches must be actual booleans; duplicate required-timeframe declarations are rejected. Added duplicate-snapshot and non-boolean closed-bar tests. Commits: `259d665254cddd2898b5cd6a7d5e75ed23df74f5`, `82e2e1f03f29c1977c3ba96efa92052ce8f52624`. No new executable test result is available for these follow-up commits.


## 2026-12-14 follow-up — evaluator feature catalog and price-structure derivation

- Added `backend/strategy_v2/application/native_feature_catalog.py`: all inputs referenced by the current entry/exit evaluators are catalogued as `direct`, `derived_pending`, or `context_pending`. Direct aliases require explicit asset symbol + timeframe + source field. Pending features cannot be silently mapped; missing symbols and unknown feature keys fail closed. The catalog includes a coverage report for future migration/parity evidence.
- Added `backend/strategy_v2/application/native_price_features.py`: derives completed-bar 5m/15m OHLC values, previous closes/lows, 15m returns, range midpoints, MA5/MA20, prior-window breakout high (excludes current bar), prior support low and 15m bar age. It validates timezone, strict timestamp ordering, closed bars, no future bars, freshness and warmup. It does not fabricate index regime, stock linkage, prior-day habit signals or PRE phase.
- Added tests `tests/strategy_v2/test_native_feature_catalog.py` and `tests/strategy_v2/test_native_price_features.py`. Tests cover direct mappings by asset/timeframe, fail-closed pending mappings, missing symbols/unknown keys, point-in-time price derivation, exclusion of current bar from breakout resistance, stale/future/forming bars and insufficient warmup.
- Corrected catalog classification: previous 15m close and previous 5m close/low are derived historical fields, not native IndicatorSnapshot aliases.
- These modules are still **not wired** to the V1 SQLite adapter, `V1StrategyFeatureProvider`, native decision pipeline, backtest or paper runtime. The catalog's direct aliases are a reviewed contract, not proof that all corresponding snapshots are already being constructed in production. The price-structure derivation requires an upstream caller to provide the exact 5m/15m Bar sequences from the same decision `as_of`.
- Commits: `b4fd1aff8d482ba11bbc3a66c92e5f252b72a3c6`, `d15d6205539220e30ac74a4ca4918936d1a6e114`, `d2682754243e8a3a13d6438b0f0b65c3082dc81b`, `68b1868c9212092bc2b524ae25bd3d32aef246c9`, `87465ca52ad43fb38ce113884b327db295232c9a`, `35c48fe17288b7da17478f70458c251b72f68da3`.
- CI run #3461: https://github.com/laodongAI/stock_analyze/actions/runs/49278447275. Backend and frontend jobs both show completed failure but `steps=null`, with no logs. This is runner/job provisioning evidence only; pytest, typecheck and build execution are not evidenced. Status remains **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_INTEGRATED**.


## 2026-12-14 follow-up — V1 read-only adapter to V2 multi-asset indicator snapshots

- Added `backend/strategy_v2/application/native_market_feature_provider.py`. It calls the existing read-only `V1SQLiteMarketDataAdapter.indicator_request` for each explicit bond/stock/index/sector symbol and each requested 5m/15m/30m/1d timeframe, runs the V2 `IndicatorService`, and emits `FeatureSnapshot` records with the exact `as_of`, per-timeframe bar timestamp, source revision, price basis, raw OHLCV, indicator values, previous indicator values, and independent feature validity/freshness/warmup flags.
- Freshness thresholds are explicit and configurable (default 5m=8m, 15m=20m, 30m=40m, daily=4d). Stale features remain marked stale; they are not promoted to fresh. Missing bars, invalid asset identity, unsupported periods, timezone-naive decision time and future-bar conditions fail closed.
- Added `tests/strategy_v2/test_native_market_feature_provider.py` with fake read-only adapter + real indicator calculation to cover multi-asset/multi-timeframe snapshots, previous indicator values, raw OHLCV, warmup and freshness propagation.
- This now connects the existing V1 SQLite adapter to V2 indicator snapshots, but it is still a provider component only. It has not yet been called by the native decision pipeline or historical context builder, and the catalog's derived/context-pending keys remain unavailable until their dedicated implementations exist. No real local database was queried in this session.
- Commits: `9045efa14cd39c8269ddf90664a4b35a62af71ae`, `7dcff479733f840b7e4c09c4e999f577254c592c`, `7c400b20182ec3d3c6ea19f90c645679d7906d76`.


## 2026-12-14 follow-up — direct evaluator view composition

- Added `backend/strategy_v2/application/native_evaluator_feature_builder.py` to connect the multi-asset provider, explicit feature catalog and point-in-time multi-timeframe assembler. It constructs the 5m/15m/30m/daily snapshot set and returns only the direct-mapping subset with source provenance and per-feature quality. The 5m primary timeframe is mandatory.
- The builder deliberately refuses `derived_pending` and `context_pending` evaluator inputs before loading data. This prevents the current partial mapping from being mistaken for a complete entry/exit payload. Added tests for multi-asset direct aliases, all four timeframes, metadata and explicit rejection of pending `idx_regime15`.
- This is a tested-by-design composition path, not yet invoked by `native_decision_pipeline`. It cannot currently provide a complete entry/exit evaluator feature map; index regime, session phase, prior-session habits, stock returns and several 15m price structures remain pending or are supplied by the separate price-structure function. No production strategy execution has been enabled.
- Commits: `e1ca2dcfc808a050a57541c7ec7033b24852dd1c`, `d98f0a80ba4cb2312ec452869e0d1a617f84cc1d`, `c6f7beb80b859703cf2ff51674d6d4d3b979b2b9`, `d9063c92bd713028f5b261f394cdf26ef2c683be`.


## 2026-12-14 follow-up — V1 semantic parity corrections

- Audited `stock_analysis/strategy_set_rules.py` and `stock_analysis/indicators.py` directly. Confirmed that V1 forming `j15l/k15l/d15l` is calculated from the previous completed 15m KDJ state plus the current 5m bucket's partial OHLC; it is not a direct 15m indicator alias. V1 `c15_ret` is `close/open - 1`; `c15_mid` is `(open+close)/2`; breakout high is the previous 8 completed 15m highs; support uses the immediately previous 15m low.
- V1 `vr5`, `c15_vr`, and `idx_vr15` use same-clock-slot prior-volume median (last five same slots, minimum two) and then a prior-20-bar rolling median fallback (minimum eight). V2 IndicatorService's rolling mean volume ratio is not equivalent. The catalog now marks forming KDJ, V1 15m aggregated KDJ, V1 volume ratios and stock 15m MACD as pending derivations rather than claiming false direct mappings.
- Updated `native_price_features.py` to V1 price/volume semantics, with volume ratios invalid unless the caller proves trusted volume metadata. Added `aggregate_completed_15m_from_5m` and `derive_price_structure_features_from_5m` to reproduce V1's 15m bucket-end convention using only completed 5m bars.
- Tests updated to assert the strict mapping boundary, V1 close/open return, V1 midpoint, prior-8-bar breakout, immediately previous low, same-slot median volume ratio, fail-closed untrusted volume and 5m-to-15m bucket aggregation.
- Commits: `a8271bc2a30adb2e2804649d96ee8a62fe01637e`, `54ef939038e8e9bacf8187b55b2b19de9063d05c`, `eea27ead427cb5ff41577a1bcb3e04d810b0a9d0`, `85bdc8a4a515db3b703f5ed8c956be34a11d7064`, `632a3946efa48d00bae1537153391ca9c28b9abe`, `23f0c7fc9aebb1ae5a3ddf05df29ad8f1f66f207`, `cc2f0f83f1f89bc41308300f52c17cfdccc3d136`, `52d74cbdc821dc04ddc6f26c27c5a89a24015da9`.
- CI run #3480: https://github.com/laodongAI/stock_analyze/actions/runs/49279280436. Both jobs completed failure with `steps=null`, no logs and no executed commands evidenced. Status remains **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_INTEGRATED**.


## 2026-12-14 follow-up — continuous-session parity and V1 mapping guardrails

- Native 5m market snapshots now apply the same continuous-session window filter as V1 `strategy_set_rules._to_bars`: morning bars whose interval begins before 09:30 or ends after 11:30 are excluded; afternoon bars must begin at/after 13:00 and end by 15:00. The source revision is re-hashed over the exact filtered OHLCV set so replay evidence reflects the consumed data.
- Native 15m aggregation uses the V1 bucket-end convention `(dt - 1 second).floor(15m) + 15m`, preserving the 09:45/10:00/... and 13:15/... session boundaries. This is an aggregation utility; full forming-bar KDJ is still pending.
- The mapping catalog was corrected to prevent false equivalence: `j15l/k15l/d15l` are forming-15m KDJ fields, `c15_*` KDJ/volume features are built from V1 5m-to-15m aggregation, `vr5/c15_vr/idx_vr15` use V1 same-clock-slot median volume, and `stk_hist15` is derived from stock 5m aggregation. They are blocked from direct indicator aliases.
- Test fixtures now use actual A-share session timestamps. No test execution has been evidenced because CI #3484 still reports completed failure with `steps=null` and no logs. Source-only status remains unchanged.
- Commits: `246b539ddb067db09eb4f12f7239bec4c414e383`, `c7d67141697e12e662aa938accd382f9f51d845b`, `81183010720a9d286f5381f076d94d2b958d463f`.
- CI run #3484: https://github.com/laodongAI/stock_analyze/actions/runs/49279493752 — backend and frontend jobs both have no step records/logs; no pytest/typecheck/build result is available.


## 2026-12-14 follow-up — V1 forming-15m KDJ derivation

- Added `backend/strategy_v2/application/native_forming_kdj.py`. It calculates the V1 `j15l/k15l/d15l` values from the last completed 15m KDJ state plus the current 5m bucket's partial high/low/close for PRE and POST; AT uses the newly completed 15m KDJ. It also emits the completed `c15_j/k/d` and previous values, `phase`, `mod`, `node_mod`, `f15_bars`, and point-in-time provenance.
- KDJ initialization and smoothing were aligned to V1 `kdj()`: first K/D are initialized from the first RSV, then recursively smoothed with alpha=1/3. The forming-bar calculation uses the previous eight completed 15m lows/highs plus the current partial bucket, matching V1 `ll8/hh8` semantics. The builder filters to the V1 continuous session and requires at least 30 completed 5m bars, matching V1 decision-frame minimum history.
- The mapping catalog now distinguishes direct, derived-ready, derived-pending, context-ready and context-pending features. Forming KDJ, completed 15m KDJ, V1 price/volume features and phase/time fields are marked derived/context-ready through their dedicated builders; index regime, index slot-volume, stock 15m MACD, day returns and prior-session habit fields remain pending. Direct alias builder refuses every non-direct feature.
- Added `tests/strategy_v2/test_native_forming_kdj.py` for PRE/AT/POST, completed-vs-forming separation, and minimum history; mapping tests were updated for derived-ready statuses.
- Commits: `4c4a869bccfc9b6e5ef0e11af4514e691be4cada`, `bca59723740cc9a1f6b6a4e05c9e3e868e706e4c`, `50f579c157ac934a19c59a2f7f858f9c1bfde8b6`, `a41415e818df098a3faf3c5b3f09c901aec2b9c9`, `7ee453c5bb24a3355a56936c3b63c7dc9822887d`, `7afbc4cc206d8c62d0a2534f9517ab656d00ec19`, `b04c9aef202fac8f905137da3e02dec49a1f4f86`, `bd444e837e00fb607727bac8edc4faa2a4f9eee9`.
- CI run #3494: https://github.com/laodongAI/stock_analyze/actions/runs/49279925037. Both backend and frontend jobs still have `steps=null` and no logs. No test command has been evidenced as executed. Status remains **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_INTEGRATED**.


## 2026-12-14 follow-up — native stock/index context feature builders

- Added `native_context_features.py`: derives the V1 stock three-bar 5m return and stock 15m MACD histogram, plus index 15m MACD histogram/regime, prior-only 15m volume ratio and red-zone-entry-with-volume event from completed 5m OHLCV.
- MACD uses the V1 formula (EMA spans 12/26/9, adjust=False, histogram = 2 × (DIF−DEA)); 5m bars are aggregated using the V1 continuous-session bucket convention. Stock/index inputs have separate source revision, price basis, timestamps and per-feature quality metadata.
- Index volume-dependent features remain invalid unless volume provenance is explicitly trusted. No default volume trust is assumed. Future, forming, stale, or insufficient-history inputs fail closed.
- Added `test_native_context_features.py`; tests are source committed only. They have not run because Actions jobs still have no runner steps/logs. This does not establish parity against live or historical market data.
- Commit(s): see native context feature builder and test commits in the repository history. Status: **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_INTEGRATED**.

- Follow-up implementation commits: builder `2e58f76df5f47b5eebfc13e53e7c84bb6517c641`, quality/provenance correction `1de61f34f853747b42c49712b3b09a6c0563a998`, `e21657086a7a168ec8277218ea3bcea9c521e702`; test source `d948fb36040be7a3cf8c62ed29b343a50b327a08`, corrected session fixtures `001e01c8ff368f2774afc9fabf73f8df37b43c84`, `1efb6719fe1903ebf882f297e41bd4be5112dbfd`; catalog `c42152e1504e78fad5152dbe12f3049a60e3a90f`.
- These builders are not yet wired into the unified multi-timeframe snapshot assembler or decision runtime. The mapping catalog now describes their outputs as derived-ready, which means a dedicated builder exists—not that a production provider invokes it. Integration and V1 golden-vector parity remain pending.


## 2026-12-14 follow-up — V1 migration scope and multi-timeframe runtime foundation

- **Migration status remains NOT COMPLETE.** The preset importer now enumerates every immutable version returned by `strategy_set_store.list_versions()`, with the six built-in V1 presets as fallback when a built-in v1 record is absent. A version-specific V2 asset/suite key includes the exact V1 version. This covers the V1 StrategySet version store only.
- Added `stock_analysis.strategy_repository.list_all_versions()` and `backend/strategy_v2/application/v1_migration_audit.py`. The audit explicitly reports typed strategy versions, six preset families, V1 rule-engine styles, fusion configs and selection history. Typed strategy repository versions, arbitrary `strategy_fusion` configs, combination-selection history and their behavior parity are still not imported. The audit's overall acceptance remains false.
- Added `native_30m_macd.py`: six completed 5m bars per 30m bucket, V1 MACD(12,26,9), DIF/DEA dead cross, previous/current histogram and negative-histogram weakening. A staged exit evaluator consumes 5m DIF/DEA then waits for 30m confirmation; partial-exit state is not advanced until a confirmed fill is reported by the caller.
- Added `native_snapshot_provider.py`: assembles bond/stock/index 5m/15m/30m features with caller-supplied daily snapshots at one `as_of`, merging per-asset/timeframe provenance. It is connected to the pure native decision pipeline by `evaluate_native_strategy_decision_from_market_data`; this remains a research decision boundary, not a backtest or paper order executor.
- The existing `native_forming_kdj.py` is now included in that provider. PRE is accepted only when `forming_15m=true` is present; the forming KDJ and completed 15m KDJ remain separate features. A V1 `build_decision_frame` golden-vector test was added.
- Stock/index feature builders now emit correct per-feature 5m vs 15m provenance, and V1 5m/15m context golden-vector tests were added. Index volume-dependent values fail closed when volume provenance is untrusted. Previous-day low/high times now use V1 minute-of-day units. The previous-day streak fields remain invalid/pending because V1 streaks are consecutive *days*, not consecutive intraday bars; they are not allowed into a decision.
- Tests added/expanded: `test_native_30m_macd.py`, `test_native_session_features.py`, `test_native_snapshot_provider.py`, `test_native_context_features.py`, `test_native_forming_kdj.py`, `test_entry_exit_evaluators.py`, and `test_v1_native_migration.py`. All are source committed; no test execution evidence is available yet.
- The migration is not complete until every typed V1 strategy version, fusion configuration and combination binding has been inventoried/imported, every rule has exact/different/unsupported classification, and same-data parity reports explain all differences.


### Follow-up implementation commits after the previous entry

- Saved V1 StrategySet version enumeration: `186576e47b8fd7cd949384a349abfcd18648d28b`, explicit scope/result and isolated migration tests: `1157ac5b6a9faf881e23f13c144a75baaee30230`, `c0ca5656dd76c00edbbcef584a9b453a32bd0c94`, saved-version import test: `5854d22b96f56d3d9bff40d5fcef5d1f2ef6f48e`.
- V1 typed strategy inventory and audit: `4c0f9c4a78fcf0484baa9fe6f9525a751018836d`, `21cdf4fe6b04641f6e4b3772a4738c235508b320`; read-only API route: `bc11f3aaf3255fec70f0fbb5d35a9ae348c769e9`.
- 30m MACD and staged exit: `0ae7505f9a74ea61ebb67b3392a59e73359f06da`, `5394f5a8482c76f200d8bff2b2c3b36f63362993`, evaluator integration/tests `bcd70554c8aaadeb92dac7b12a1a2d2ea22ba93d`, `8d9bcc144bb19441bc437d51a51fd8e009a4b029`, `7bf150dfe09f53c3551afa1822869c968ae06ae4`.
- Multi-asset snapshot provider and decision boundary: `8ef06db9a068406f8a00a5ebe04fe77bde114bfe`, `5fc2352a94dc3fe02e1ad24c7cf5bfda8a676a5e`, `7809a19920e8be62cf2c3d1ba571e69120294dc3`; provider integration/provenance refinements `48fa9d01330327c32212f521caf861f7b42965d6`, `41b105347f2d1d718b4615f2b907a9f02f2da5df`, `c2dfa815ef2ec2254e1922265237d12fb74817cf`, `c55cd08bdfe0cffa9cfe90477bfd9342564098ce`.
- Forming KDJ is now included in the provider and PRE is gated on an explicit forming-15m proof: `6c941ee4c0e03f8d03f0c83037d18df81694aa74`, `a44784fbf58b1888b4775198e4fe735e3313ffa7`; V1 decision-frame golden vector `551fc583fb27446e4e6ccd15ec029a7bc979f5fb`; provider PRE/snapshot tests `c914ae55bea83e3ed2ca3fbc5629a077215b1f93`, `9750e295f2de6041aae81a7b8b120d2ec18932ab`.
- Stock/index 5m/15m features and V1 golden vector: `c4c091bce349e4547c5a88bb35f8f807d74104c6`, `2175e5d6f907ab75549940e0403ca0e7612945ff`, `6a9ea6ea610796e0d5628ec6ba3e2dff9f7202e2`, `8c894386583b5a855de6162fd980808ea44a48ba`, `4c385bb43dbe259f0529d9e0272335f3dada5a16`.
- V1 prior-five-day traded value, prior-two-day above-MA20 ratio and history-day count: `e264dd76abf1875b82c0a8ae690011eb2793a421`, golden vector `75c585ecfb9d0e4e610800e83881f6a4b249dc38`; wired into multi-asset snapshots in `f1ece65deeccf4305ee8a453c75d53adf557b5aa`, `c2dfa815ef2ec2254e1922265237d12fb74817cf`.
- Feature-level provenance and freshness across merged snapshots: `44cc16811cc9f43e274b0364abc7c40bdc26c80c`, `ad8ea3d7f5a76f0176c85b54b47d32d5702868dc`, `8653a38dfe89f91359454a47208718568363e184`, `8e1a51a757ab977cde297a0be8009f3e5611e9bd`, `48036a7e6f9cd2add1a879b3acbbff349c18d6d2`.

### Current acceptance boundary

- **Step 1 — partially implemented:** bond/stock/index 5m/15m/30m derived features, forming KDJ, V1 selection factors and daily snapshots now have a common as-of assembly boundary. The provider accepts daily snapshots from the authoritative upstream source; it does not itself load the market database. Full per-symbol production data loading, sector coverage, and all daily/habit factors are not complete.
- **Step 2 — feature and evaluator foundation implemented:** 30m MACD DIF/DEA, dead-cross and histogram-weakening features plus a staged exit evaluator exist. V1 parity is covered by a source-level golden-vector test but not executed. The V1 MACD exit policy is not yet connected to a paper/backtest order/fill loop.
- **Step 3 — partial:** prior-day high/low minute-of-day, morning-high observation and day returns are present. Consecutive daily open-fade/afternoon-rebound/late-selloff streaks, prior-two-day path similarity and relative-strength/support-ratio factors are still pending or fail-closed. Do not treat the approximate intra-session flags as V1-equivalent.
- **Step 4 — tests authored, not run:** forming KDJ, stock/index 15m context, selection factors and 30m MACD have V1 golden-vector tests. More golden vectors are still needed for complete day-habit/streak logic, all six entry styles, exit priority and fill accounting.
- **Step 5 — decision boundary only:** multi-asset snapshots can be passed to the pure native decision pipeline. They are not yet wired into `BacktestRunService`, the live paper monitor, or the order/fill/ledger state machine. No production paper orders are enabled by this work.
- The new read-only `GET /api/v2/strategy/migrations/v1-audit` reports the V1 source inventory. It deliberately returns overall migration acceptance false while typed strategy versions, arbitrary fusion configurations and combination-selection history remain outside the preset importer. The importer now includes all saved versions in `strategy_set_store`, not only the six built-in v1 presets.
- Latest source commit checked: `48036a7e6f9cd2add1a879b3acbbff349c18d6d2` was followed by additional source commits including selection and API changes; no push workflow run was returned for the latest head during this check. No pytest/typecheck/build execution evidence is available. Status remains **SOURCE_COMMITTED / TEST_NOT_RUN / NOT_PRODUCTION_INTEGRATED**.


## Migration-first delivery freeze — 2026-12-14

The next delivery gate is **V1 strategy migration completion**. New feature work (including further market-feature expansion, backtest/paper runtime integration and UI enhancement) is paused until this gate passes.

### V1 source families that must be migrated or explicitly classified

1. `rs_strategy_version`: every immutable StrategySet version, not only six built-in presets.
2. `fusion_strategy_version`: every user-authored fusion strategy version, preserving config, execution parameters and exact source digest.
3. `paper_strategy_presets.PRESETS`: all built-in fusion research presets, including presets not yet materialized in the database.
4. `strategy_lab.STRATEGIES`: every static research strategy, preserving trade/event kind, timeframe, builder identity, parameters, evidence and execution semantics.
5. `strategy_set_rules`, `paper_intraday_rules`, `strategy_sell_policy`, `strategy_fusion`, `paper_strategy_runtime`, `strategy_set_engine`, and `strategy_set_backtest`: executable rule engines must be mapped rule-by-rule to V2 contracts/evaluators, not merely copied as metadata.
6. `selection_snapshot`, `rs_event/rs_trade/rs_fill/rs_iteration`, and combination-selection history: preserve source run IDs, strategy/version references, snapshots and historical evidence where they belong to a migrated strategy.

### Audit correction

- `stock_analysis.strategy_repository` is the legacy typed-domain repository used by the V2 domain model; it is **not** a V1 source repository. The prior audit incorrectly counted it as V1 inventory.
- `stock_analysis.store.fusion_strategy_version` is a distinct V1 immutable strategy source and must be imported independently.
- `strategy_lab.STRATEGIES` is a static V1 research catalog and is not represented by either the StrategySet version store or the fusion version table.
- The corrected read-only audit now enumerates these source families and the relevant legacy history tables. It still returns migration acceptance false by design.
- Native contract validation now accepts any positive exact V1 source version, fixing a blocker for saved StrategySet versions above v1.

### Migration completion criteria (hard gate)

- Every source family has an exhaustive count and stable source identity/version/digest.
- Every V1 strategy version maps to V2-native immutable assets and a four-part suite where semantically applicable; event-only or legacy-engine strategies receive an explicit non-trading/research representation rather than fabricated trading behavior.
- Every rule and parameter has a source path, target contract/evaluator path, and one of `exact`, `different`, or `unsupported`, with rationale.
- Every historical combination, run, selection snapshot and execution record retains its original source reference and can be traced to the imported V2 source version.
- Re-import is idempotent; source or target hash conflicts stop migration instead of overwriting.
- V1/V2 golden vectors and same-input parity explain all differences. Unsupported behavior remains blocked from execution.
- A final migration reconciliation report proves source count = imported count + explicitly excluded count, with zero unexplained records.

**Until all criteria pass, do not mark V1 migration complete, do not retire V1 paths, and do not start subsequent feature development.**
