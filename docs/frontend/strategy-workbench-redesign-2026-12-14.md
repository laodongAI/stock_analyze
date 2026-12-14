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
