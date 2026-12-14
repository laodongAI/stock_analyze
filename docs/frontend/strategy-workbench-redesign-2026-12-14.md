# Strategy Workbench Frontend Redesign — 2026-12-14

## Goals

Redesign the Vue 3 frontend around convertible-bond trader workflows rather than the historical accumulation of pages. Preserve existing routes and APIs during migration; do not delete compatibility pages until dependency and usage audits prove they are safe to retire.

The primary workflow is:

**Configure a strategy combination → run bond selection → inspect the exact 10-bond snapshot → risk pre-review → approve/version → create a prepared simulation run → monitor signals/orders/fills/positions → review each round trip and feed findings into a new strategy version.**

A prepared run is not a started engine. An approved suite is not automatically live. No frontend action may imply real brokerage execution.

## Information architecture

### Primary trading navigation
- Alert Center
- Market / K-line
- Trading
- Positions

### Strategy Workbench
1. **Combination Center** — the single entry point for configuring the immutable strategy package: selection, buy, sell and risk references with exact versions.
2. **Strategy Assets & Builder** — node library, expression builder, asset definitions, version history and dependency inspection. It creates assets; it does not create a competing execution configuration.
3. **Experiments & Backtests** — historical data preflight, backtest jobs/runs, experiment comparison, rolling out-of-sample and regression.
4. **Paper Execution** — approved run instances, automatic selection snapshot, engine state, monitoring pool, orders, fills, positions, account ledger and event stream.
5. **Trade Review** — per-run round trips, fill lineage, FIFO lots, exit reasons, MFE/MAE evidence, parity/variance and review actions. Initially reuse the existing review APIs/pages; do not fabricate missing records.
6. **Intraday Scan** — market-wide scan and candidate drill-down; it does not replace the combination's frozen selection snapshot.

### Account & system
- Positions and account synchronization
- Data quality / data audit
- Operations

Historical routes such as strategy-loop and strategy-monitor remain reachable as compatibility/diagnostic views during migration, but should not compete visually with the canonical workflow.

## Interaction principles

- Workflow-first, not feature-first: show the next valid action based on lifecycle state.
- One primary action per stage; secondary actions live in contextual menus or detail drawers.
- Progressive disclosure: summary first, evidence/details on demand; avoid showing raw JSON as the default interface.
- Immutable version identity always visible: combination ID/version, each part ID/version, selection snapshot ID, run ID and approval status.
- Dangerous state changes require confirmation and explain consequences. A disabled action must show the unmet gate, not merely be grey.
- Never represent unknown/missing/stale data as zero, safe, passed or complete.
- Every asynchronous action exposes pending/success/failure and supports refresh/retry without duplicate submission.
- Keep keyboard shortcuts limited to a small, stable set of primary workspaces; never hijack typing, browser shortcuts or modal controls.
- Tables use fixed key columns, sortable numeric fields, filters, row drill-down and persisted selection where appropriate. Use K-line as the shared visual investigation surface.

## Page layouts

### Combination Center
- Header: selected combination, immutable version, lifecycle, last updated, primary actions.
- Left rail: searchable combination list with status and version.
- Main overview: four fixed strategy bindings (selection/buy/sell/risk), each showing asset name, exact version, validation status and edit/new-version action.
- Guided stage strip: 1) bind strategies 2) run selection 3) inspect candidate evidence 4) risk pre-review 5) create prepared run.
- Selection result: fixed summary (target 10, actual count, as-of, snapshot ID), tabs for selected / excluded / all candidates; explain score decomposition and exclusion reasons.
- Risk review: pass/fail/warning groups with source evidence, not a single green badge.
- Version history and lifecycle audit in secondary tabs/drawers.
- Do not mix strategy-node authoring into this page.

### Strategy Assets & Builder
- Left: node/feature/operator library with search and category filters.
- Center: expression graph/canvas or structured rule editor.
- Right: inputs/outputs, validation errors, sample evaluation and metadata.
- Bottom/side inspector: immutable version history and dependency graph.
- Save creates a new version; editing an approved version never mutates its historical content.

### Experiments & Backtests
- Top: selected combination version and frozen data/snapshot context.
- Left: experiment configuration and preflight.
- Center: job progress / run list.
- Right: report summary and comparison.
- Report tabs: equity/drawdown, trade list, per-trade evidence, market regime, costs/slippage, OOS and ablation.
- K-line replay opens the shared chart with the run, symbol, timeframe and event cursor.

### Paper Execution
- Persistent top strip: run ID, combination version, approval, engine state, market-data freshness, execution readiness.
- Main monitor: fixed 10-bond pool, signals, pending orders, fills, open positions.
- Secondary tabs: orders, fills, account ledger, events, risk alerts, run evidence.
- Manual paper account is visibly separated from automatic strategy run accounts.
- Start/pause/resume/stop actions are explicit and guarded; show why execution is blocked.
- Never hide partial fills, remaining frozen cash, expiry/cancel status or stale quote state.

### Trade Review
- Left: run and symbol filter.
- Main: round-trip list with PnL, duration, entry/exit reasons and strategy version.
- Detail: entry fill → FIFO lot → exit fill lineage, K-line with entry/exit markers, MFE/MAE points and source bars.
- Variance panel: field-level expected/actual, source IDs, missing/extra records and explanation status.
- Distinguish “not available”, “not calculated”, “mismatch” and “verified”.

## Component architecture

Build shared components under `frontend/src/modules/strategy-workbench/`:
- `components/WorkflowHeader.vue`
- `components/WorkflowStepper.vue`
- `components/StrategyBindingCard.vue`
- `components/EvidenceStatus.vue`
- `components/RunIdentityBar.vue`
- `components/SelectionResultTable.vue`
- `components/FillLineage.vue`
- `components/VarianceTable.vue`
- `components/ReviewKlineWorkspace.vue`

Keep API clients and domain types separate from presentation. Pages orchestrate state and route transitions; reusable components render evidence and actions. Avoid one giant view with many unrelated API calls. Use composables for polling, request cancellation/stale response protection, lifecycle gates and formatting.

## Migration sequence

1. Navigation and application shell: consolidate entry points without deleting routes.
2. Combination Center: split overview, bindings, selection, risk review, version/audit into components; keep the existing API contracts.
3. Asset Builder: isolate node editor, strategy editor, version inspector and suite binding.
4. Paper Execution: split automatic run monitor, manual paper account, order/fill/ledger/event panels.
5. Trade Review: implement fill lineage and structured variance rendering against real review API responses.
6. Experiments & Backtests: unify run selection, report and K-line replay.
7. Remove/hide legacy entry points only after route usage, API dependencies and replacement acceptance are documented.

## Acceptance gates

- Frontend typecheck and production build.
- Each stage can be completed by navigating from the canonical workflow, without manually entering bond codes or IDs.
- Combination version and all four strategy part versions remain exact through selection snapshot, risk report and run instance.
- Selection shows all candidates, selected and excluded rows, score reasons and exact snapshot identity; no fake 10/10 success.
- Risk pre-review exposes evidence and blocks run creation on invalid/missing mandatory evidence.
- Paper run shows fixed pool, signals, orders, fills, partial fills, positions, cash freeze/release, event history and run identity.
- Review maps persisted fill IDs to FIFO lots and source bars; missing mappings remain visibly unresolved.
- K-line replay works from selection, signal, order, fill and review views.
- No unapproved strategy can open positions; no prepared run is presented as executing.
- Existing compatibility routes remain reachable until replacement acceptance is complete.


## First implementation slice (2026-12-14)

- Application navigation now presents four high-frequency trading workspaces, then a single Strategy Workbench grouped by assets/building, experiments/validation and paper execution. Account/data and operations are separate.
- Strategy-related route count has not been reduced by deleting pages. Compatibility views remain reachable and are explicitly labeled as compatibility/legacy entries.
- Numeric shortcuts are now a stable seven-workspace mapping: alerts, market chart, trading, positions, combination center, paper execution and backtest. They are not derived from the total route count and still yield to text inputs, modifiers and modal overlays.
- Added a shared four-stage workflow navigation component and integrated it into Combination Center, Backtest, Paper Execution and Strategy Research: combination → validation → execution → review.
- Added compact sidebar group labels, hierarchy spacing and shortcut hint styling.
- Implementation commits: navigation `f55e39ad0c0f0f23f15aa899823cd79c47113898`; shortcut cleanup `7519983ee0b162c3421afa372d8c14e4df5aeacb`; sidebar styling `1e7278424f7410ca0591fa83611173f3943ba9d9`; workflow nav component `4e496df74de78108c67f1ad59c07bfef082e8e3c`; combination integration `d21c133f0e14bc5eb0fe3c5274aaf855a74a5e8c`; paper integration `423304638fee9a159e7bd35523c85eceaeeb1def`; backtest integration `553135af185b3f35ecd8d4c565c03bde4ecb35b9`; research integration `1d1530324813866f265af470026c0e8dd59910f0`.
- Not yet implemented: detailed page decomposition, evidence-first review panels, unified order/fill/ledger tabs, K-line replay unification, responsive interaction testing and actual frontend build/typecheck.
- Acceptance status: UI navigation/workflow shell source committed; visual/browser acceptance NOT_RUN; typecheck/build NOT_RUN. CI runner provisioning remains a blocker and must not be represented as a frontend pass.


## Combination Center — first page-level decomposition (continued)

- Replaced the single long detail scroll with five task tabs: **Combination Overview**, **Selection Results**, **Risk & Version**, **Approval & Evidence**, and **Paper Run Instances**. The active detail tab resets to overview when the user switches combination or version, avoiding a stale context.
- The overview retains immutable combination identity and the four exact strategy bindings; missing bindings are visually distinct from pinned versions.
- Extracted the four strategy bindings into reusable `StrategyBindingCard.vue`, with explicit pinned/missing status and the bound strategy ID/version.
- Added local search for combinations by name, ID, lifecycle state or version; the list remains selected independently of detail tabs and is sticky on wide layouts.
- Selection evidence, excluded candidates, full candidate list, snapshot history, change history and forward performance remain intact in the Selection Results tab; no records or API calls were fabricated.
- Risk limits/version digest/diff are separated from lifecycle transitions, evidence and audit timeline. Prepared paper-run creation and run ledger status have their own tab.
- Commits: tabbed page layout `80a737c79362debd7fd75382218867994332ba78`; binding card `8cfebd1ba507e8dd966dcbeeea0380327a679354`; binding integration `7dec48a25269ada38a740d23c6d952af04f57980`; searchable combination list `a5dd08ec0092a6ff64f7e7d8701db759156f27ac`; version-context reset `b91a3138dbcbca0a1bba53db33aaf72012bdda14`.
- Structural source check: script/template/style top-level blocks and tab/pane open-close counts were checked against GitHub source; this is not a Vue compiler or browser test.
- Remaining page work: split selection result tables, risk evidence, lifecycle timeline and run instance table into independent presentational components; replace raw JSON rule detail with readable field groups; add a side-by-side version comparison; add row-level K-line drill-through where API supports it.
- Acceptance status: SOURCE_COMMITTED; typecheck/build/browser interaction NOT_RUN.


### Combination Center — selection result component extraction
- Extracted selected, excluded and all-candidate tables into `SelectionResultTabs.vue`. The component receives the actual API-backed item list and the existing score-parts formatter; it does not compute or invent selection decisions.
- Empty results have a dedicated empty state. Selected rows retain score breakdown and selection reasons; excluded rows retain explicit exclusion reasons; all candidates retain the selected/excluded decision.
- Commit: `378edf4c4f1b3d4c3c6e542fed7f743dda0db1d7`; integration: `dbf6152883106cfe5f144ac05e9b36bee60ffc53`.
- This reduces template complexity while preserving the existing data contract. Vue typecheck/build and browser table interactions remain NOT_RUN.


### CI status for this continuation
- Latest run #3196 (`49242750789`) on commit `89154c6fb60b07843b4395f1270d0a6115a53407`: both Frontend and Backend jobs failed before runner allocation (`runner_id=0`, empty runner name, zero steps).
- Run #3195 (`49242733456`) has the same pre-execution failure. No Vue typecheck, build, or pytest command ran.
- Frontend acceptance remains SOURCE_COMMITTED / STRUCTURAL_SOURCE_CHECK_ONLY; compiler, build and browser acceptance NOT_RUN.


## Paper Execution — automatic/manual separation and task tabs

- Inspected the existing PaperLiveView data and template boundaries before changing layout. It already separated automatic and manual account contexts, but automatic strategy admission, current positions, order queue and event stream were visually presented as a long continuation below the manual-account area in the template.
- Added a dedicated inner workspace navigation for automatic strategy monitoring: **Strategy Admission**, **Paper Positions**, and **Orders & Events**. The automatic engine/preflight/market-regime/metrics and fixed watchlist remain in the automatic workspace; the manual account and manual order form remain under the separate Manual Paper Trading workspace.
- Preserved existing API calls, data sources, order tracing drawer, K-line replay handlers, manual account isolation and execution gates. No real brokerage operation was added.
- Commit: `1011f405a9e6248555e309cc330fd4ccc0fbd6ef`.
- Structural source check: PaperLiveView has one SFC script/template/style block, two tab groups with balanced tab panes. This is not compiler or browser acceptance.
- Still required: verify tab visibility and preflight deep-links in a browser; ensure manual account operations remain isolated; later extract the event trace drawer and position/queue tables into components.
- Acceptance status: SOURCE_COMMITTED; typecheck/build/browser interaction NOT_RUN.


### CI runner check after Paper Execution changes
- Run #3202 (`49243148187`) for documentation commit `6ebc3b891e6cfc23256a26359f7a9bbe23e2a872`: Frontend and Backend jobs both failed before execution with `runner_id=0`, empty runner name and zero steps. No frontend typecheck/build or backend tests ran.
- This is still a runner-allocation failure, not a compiler/test result. Do not mark the frontend slice accepted.


## Trade Review — connect the real V2 native review API

- Audited the existing V2 API routes before building the UI. The server already exposes `POST /api/v2/strategy/backtests/runs/{run_id}/review` and `GET .../review`; the old Strategy Research Center report tab is a different legacy experiment/report API and must not be mislabeled as the V2 FIFO trade review.
- Added typed frontend API client methods and `StrategyNativeReviewPanel.vue`, then connected the previously empty V2 Workbench “策略复盘” tab. The completed/blocked run result now exposes a “生成 / 查看逐笔复盘” action that carries the exact run ID into the review workspace.
- The review panel displays report/run/snapshot/hash identity; FIFO closed lots with entry_fill_id and exit_fill_id; open lots; realized loss and blocked-buy/unfilled-sell findings with evidence references; metric formula/observation/price basis and future-data/cost flags; fixed strategy version refs; decision evidence manifest; MFE/MAE coverage counts.
- MFE/MAE missing values remain displayed as unknown rather than zero. The panel warns when full coverage is not available. A run without a formal report cannot be silently promoted to review success; the server remains the gate.
- Added a K-line drill-through from each closed trade to the symbol's chart page. This is a chart lookup, not yet a run-scoped replay: the exact same-run event/Bar replay overlay remains a separate task until a V2 run-scoped chart endpoint is wired.
- Workflow navigation now routes the review stage directly to `/strategy-v2?tab=reviews`; StrategyV2Workbench reads the query and activates the review tab. The legacy StrategyResearchCenter is correctly marked as the validation/research stage rather than trade review.
- Commits: review API client `0c40e6f73a2651045d42fb4a62795ae65e85f2f2`; review panel `e67be77c3fa33fdffcb189a18ddcf2e3f8bbad43`; workbench integration `bfac9f1f454562a417cff3a2b6cb4d976cadc8fb`; K-line drill-through `4e88c449ce7a217ea2bea66160d8dce701d794bd`; workflow route `2e5fd66f6cc3c30d955618e36e0f079dac654d56`; query activation `67efb134a0105fe560ce14e49039fab4ed15c2a3`; research stage correction `608ff144a25315ea417ed720066216e669bdb9af`.
- Acceptance status: SOURCE_COMMITTED; Vue typecheck/build/browser/API integration NOT_RUN. No real V2 run has been loaded or reviewed in this turn.


### CI status after native review integration
- Run #3213 (`49243923400`) for design-log commit `f4dd036c22567190697a2f943404d2da88b55976`: Frontend and Backend jobs both failed before execution with `runner_id=0`, empty runner name and zero steps.
- No typecheck, build or pytest command ran. Review UI remains SOURCE_COMMITTED / TEST_NOT_RUN.


### Trade Review — structured FIFO mismatch rendering
- The review endpoint's FIFO conflict is HTTP 409 with a structured `detail` object (`message`, `differences`, `difference_count_returned`, `truncated`). The shared request layer previously discarded that object and exposed only `HTTP 409`, which would have hidden the most useful reconciliation evidence.
- Extended `ApiError` to preserve `detail` and select a readable message from FastAPI detail payloads. The native review panel now renders each FIFO difference with scope, symbol, trade ID, entry/exit fill IDs, field, expected report value and actual reconstructed value; structured objects are JSON-formatted and the 200-row truncation warning is explicit.
- Missing MFE/MAE values are formatted as “—” (including null/undefined), never 0.00%.
- Commits: structured API error preservation `8ef7b0a83000476fe7f6615176d2f628423f4df7`; FIFO diff UI `c9e59bc90c92dfebaae8ad98acee17f734ee8556`; value formatting `7dd64bb85025d7e0327a2a6e80141dc5eaeb460d`; missing excursion formatting `1230d0f4266e0ca77e4056db09300ae69b0d7f31`.
- Acceptance: SOURCE_COMMITTED; no real HTTP 409 has been exercised from a browser and no frontend compiler/build has run.


### CI runner check after FIFO mismatch UI changes
- Run #3218 (`49244187851`) for `7dd64bb85025d7e0327a2a6e80141dc5eaeb460d`: backend and frontend jobs both failed before execution (`runner_id=0`, empty runner name, zero steps).
- No typecheck/build or pytest was executed. The review and mismatch UI remains TEST_NOT_RUN.


### V2 run-scoped K-line replay — implemented, acceptance pending
- Added `GET /api/v2/strategy/backtests/runs/{run_id}/replay-kline?code=&start_at=&end_at=`. It reads the exact run's persisted decision-evidence records and formal backtest report; requires completed/blocked run, matching report/run/snapshot, complete market-bar manifest and valid closed OHLCV bars. It never falls back to current/live market data.
- The API returns the persisted OHLCV sequence, timeframe, exact run/snapshot provenance, FIFO entry/exit markers and MFE/MAE extrema markers. MA5/10/20, MACD, KDJ and RSI are calculated from the returned run-scoped close-bar sequence, not from a second live data request.
- Added a replay endpoint test file covering persisted-bar provenance, OHLC ordering, trade and MFE/MAE markers, indicator array lengths, incomplete manifest fail-closed behavior, invalid symbol and invalid time range. Tests are committed but not run.
- The native review FIFO trade table now opens a new chart tab with the exact run ID, symbol and trade holding interval. DetailView routes this to the V2 replay endpoint; the chart identifies it as V2 persisted evidence and shows timeframe/run identity. KLineMultiPanel renders dedicated MFE peak and MAE trough markers.
- Commits: replay API `6c0ab212fbdf9ede6bd7026b349a79ca5956fff7`; API validation/fill count `509b469b9b8c37325e06c994e3a8f8b72a2e7059`; endpoint tests `c7186e47d959da8a28f61709452908771d64a918`; DetailView API integration `7d444a0a92e13b2c8d31001bd84558d1900026d0`; FIFO row link `82736dc57bb16615bf9264c3e58befe9b37e696f`; MFE/MAE marker styles `9204de20027211c8c5d4d865d4f540887b51567c`; chart identity/provenance `319fd5462ab8026d4536841bb40523986984f3ad`; replay range watcher `f329871c4e36484e453bee2af6e335c2b3d964dd`; finite-number import `e326891472759dae031a8f30335e692468232259`.
- Source inspection found and fixed a missing `math` import used by the new finite-OHLCV validator before stopping. Acceptance remains TEST_NOT_RUN; no real V2 run replay has yet been exercised in browser.

### CI runner allocation remains a hard blocker
- Run #3230 (`49245178551`) for `e326891472759dae031a8f30335e692468232259` again failed before execution. Backend and frontend jobs both report `runner_id=0`, empty runner name and zero steps.
- This is runner allocation/provisioning failure, not a failing test suite. No pytest, typecheck or build ran.


### Replay integrity hardening and indicator warm-up
- The replay endpoint now independently checks each selected evidence record and payload against the requested run ID, run snapshot, symbol, timeframe, closed-bar flag, as_of/bar_timestamp and the embedded market-bar timestamp/timeframe. The SQLite repository verifies each payload hash before returning the evidence.
- It now includes up to 26 preceding same-run bars as an indicator warm-up window while keeping the requested trade holding interval as the visible focus. The response records `warmup_bar_count` in provenance. This avoids restarting MACD/MA/KDJ/RSI calculations at the entry fill and misrepresenting the initial indicator state.
- The replay tests now assert warm-up inclusion and that every indicator array aligns with the returned bar sequence.
- Commits: same-run warm-up `1d51b3e3f815a2f3dd53200f4536855e376d8094`; warm-up test fixture `e10d4b20f2a09343c638d3415b759182971ce8f0`; aligned array assertion `d45d03eaaafb89d8abb5e250f58437b823acbe3c`; run/snapshot/closed-bar identity checks `65da6fd41de318290abbc6e3a2ffe84900235ef0`; identity test fixture `3cb6a47026628c0a4349ee5bf5103a1d212c55c0`.
- These checks are source-reviewed but remain TEST_NOT_RUN pending runner recovery.


## Follow-up implementation slice — combination workflow readiness

- Added a version-bound five-stage readiness strip to the Combination Center: four exact strategy bindings, ready 10-bond selection snapshot, valid server risk-review evidence, lifecycle approval, and prepared run bound to the same combination version and selection snapshot.
- The strip reads the currently selected immutable version and its loaded evidence; it does not infer missing state as success. A prepared run is explicitly described as not started and not authorized for real brokerage execution.
- Responsive layout collapses from five columns to two and then one column on narrower viewports.
- Commit: `3c1618184b067b878d060d2f74f4b43ba9e639aa`.
- Status: **SOURCE_COMMITTED / TEST_NOT_RUN**. Typecheck, production build, browser operation and real API evidence remain pending.
