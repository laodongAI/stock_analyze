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
| M-01 | A1,A8,C9,E4,E8 | Risk review distinguishes environment-not-ready, invalid/stale data, and strategy violation; remains fail-closed. A real legal OOS sample must pass without bypasses and bind report hash, suite version, snapshot, and run. | `backend/strategy_v2/application/risk_review.py`; `infrastructure/suite_repository.py`; risk/backtest services | Real historical OOS fixture, persisted report and hash verification, approval/snapshot/run DB consistency; negative tests for each error class | RUNTIME_NOT_DEMONSTRATED |
| M-02 | A5,A6,D2,G3,C11 | Each feature has a versioned formula, units, warm-up, missing-data policy, timeframe/alignment rules, and golden vectors. Preserve distinct volume-ratio definitions; do not silently replace one formula with another. Add BOLL only after its formula/API/node/UI contract is defined. | `backend/strategy_v2/indicators/service.py`; legacy indicator/rule modules | Executed parity/golden-vector tests; warm-up, zero-volume, missing-volume, timezone and stock/bond alignment tests | PARTIAL |
| M-03 | B5,E3,G2,G5 | Define canonical identity for decision/order/fill/cancel/ledger events; idempotent retries must not duplicate cash, position, or fills. Preserve partial-fill and restart-recovery semantics. | V1 strategy-set and V2 execution/paper repositories | Cross-path contract tests, duplicate/reordered event tests, restart/replay ledger reconciliation | NEEDS_REPRO |
| M-04 | A9,B10,F7,G6 | Map routes, inbound links, components, APIs, permissions and tests before any removal. Consolidate user journeys only after replacement workflows pass. | `frontend/src/router/index.ts`; strategy center views | Route graph, component import graph, navigation usability acceptance; redirect/backlink tests | PARTIAL |
| M-05 | B12,B13,H3,H5 | Every requirement maps to code, API, page, persistence, automated test, runtime evidence, owner and status. Keep source audit and implementation status synchronized. | `docs/strategy-v2/audit-2026-12-14.md`; Issue #19 | Complete traceability rows and evidence links; no status inferred from file existence | PARTIAL |
| M-06 | A7,G8 | One authoritative schema owner per table; migrations are ordered, repeatable, and tested against existing databases. | `fusion_live.py`; paper schema modules | DDL comparison, migration tests from old DB, schema fingerprint and rollback test | NEEDS_REPRO |
| M-07 | A2,B8,B9,G1,E6,E7 | Review-metric parity must run against the same persisted trade/event sample and pinned V1 version. Explain every delta. Then migrate evolution/regression capability; keep V1 read-only until accepted. Do not call review parity strategy/return parity. | `review_parity_service.py`; `review_calculators.py`; V1 review/evolution modules | Completed real V2 run, pinned V1 strategy, persisted parity report, per-field diff explanation; same-condition regression report | RUNTIME_NOT_DEMONSTRATED |
| M-08 | C4,F2 | Render existing equity and drawdown series with explicit fee/capital/time semantics. Do not claim single-symbol series proves multi-bond portfolio equity. | `application/backtest_runner.py`; report API and V2 frontend | API contract test plus browser evidence; separate multi-bond portfolio ledger acceptance | PARTIAL |
| M-09 | B4,C5,F1 | Expose separate signal, decision-bar, order-submit, fill, cancel/expire timestamps and partial-fill sequence. Validate gap/limit/suspension/expiry/delisting behavior. | execution model; V1 order/fill store; ledger API/UI | Event-timeline fixture with multiple fills and nullable legacy fields; execution scenario tests | PARTIAL |
| M-10 | B1,B2,B7,C1,F3,F4 | Expand bond-aware nodes and graph editor only with node schema/version, AST path, typed inputs/outputs, unknown-state behavior and node effectiveness attribution. | `domain/builtin_nodes.py`; `ExpressionBuilder.vue`; review evidence | Node contract tests, graph serialization round-trip, node-level OOS statistics with sample counts | SOURCE_CONFIRMED gap; analytics RUNTIME_NOT_DEMONSTRATED |
| M-11 | C2,C3,F5,F6 | Add monthly/yearly return distribution, holding-period/frequency, loss Pareto and regime-grouped results using persisted trade/equity facts. | review/backtest report services | Calculation tests on hand-calculated fixtures; chart/API acceptance | NEEDS_REPRO |
| M-12 | C6,C7,C8,D1,D3,D4,D6,D7,D8,D9,E1,E2,E5 | Improve bond risk context, market-data access, durable operational metrics and measured performance. Every index/cache/refactor requires representative SQL/profile baselines and write-cost checks. | data/store/http/ops modules | EXPLAIN QUERY PLAN, benchmark before/after, DB lock and worker metrics, API payload measurements, service recovery drill | NEEDS_REPRO |
| M-13 | A3,A4 | Verify direct-call and HTTP-call contracts separately. Router functions must not leak FastAPI Query objects into domain calls; providers must return the declared typed object or a documented adapter. | `backend/strategy_v2/api/router.py`; V1 provider and consumer contracts | Direct invocation tests, FastAPI TestClient tests, runtime type assertions and provider fixtures | NEEDS_REPRO |
| M-14 | H1,H2 | CI must produce real job steps and logs for full backend pytest and frontend typecheck/build. A runner initialization failure is BLOCKED, not a green test and not a pytest failure. | `.github/workflows/ci.yml` | Non-empty job steps, uploaded diagnostic artifacts, test counts/exit codes and build result on pinned SHA | BLOCKED pending Actions execution |

## CI baseline and immediate action

Workflow source already defines backend `python -m pytest -q` and frontend `pnpm run build` (including the configured frontend typecheck/build script). The latest audited push run, [#2920](https://github.com/laodongAI/stock_analyze/actions/runs/49215474747), completed as failure with empty job steps. This is an Actions job/runner initialization failure, not an observed pytest or frontend build failure.

A retry of failed jobs for run #2920 has been requested. Record its new attempt and inspect job steps/logs before changing workflow YAML. Previous audit records also describe repeated empty-step retries; if this attempt again has no steps, stop retrying blindly and investigate repository Actions runner availability/permissions/service status. Do not manufacture a green status.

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
