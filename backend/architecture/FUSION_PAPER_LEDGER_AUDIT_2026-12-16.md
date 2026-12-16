# Fusion Paper ledger audit — 2026-12-16

## Scope and evidence

Audited the current `main` implementation in:

- `backend/infrastructure/repositories/fusion_paper_ledger.py`
- `tests/test_fusion_paper_ledger_transactions.py`
- `backend/stock_analysis/fusion_live.py` (compatibility facade)
- `backend/application/services/fusion_paper_execution.py`
- `backend/application/services/fusion_paper_workers.py`
- `backend/strategy_v2/application/trade_reconstructor.py`
- `backend/infrastructure/repositories/manual_paper_stop_protection.py`

The legacy `fusion_live.py` path is now a facade; the active SQL and accounting implementation is the Infrastructure repository.

## Findings

### Cost basis: FIFO is not implemented in the current Fusion Paper schema/code

The current `fusion_paper_position` stores one aggregate `entry_price`, `quantity`, and `entry_fee`. Additional BUY fills update `entry_price` using a quantity-weighted average. Partial SELL fills allocate remaining entry fees pro rata against the aggregate open quantity and calculate realized PnL from that aggregate entry price.

There is no per-fill open-lot table, no FIFO lot-consumption routine, and no persisted lot-level remaining quantity/cost in this Fusion Paper ledger. The current behavior is weighted-average cost, not FIFO. By contrast, V2 `trade_reconstructor.py` explicitly rebuilds closed/open FIFO lots from immutable fills and fee allocation. Manual Paper's `reduce_active_stops_fifo` orders protective stop reservations by age; that is FIFO stop-reservation reduction, not FIFO position cost-basis accounting.

This is a material accounting-semantic finding. Do not describe the current implementation as FIFO, and do not migrate or silently replace the weighted-average results with FIFO. Before changing the method, compare the historical V1 ledger implementation and stored trade records from the user's real SQLite database. If V1 truly used FIFO, the migration must preserve lot-level lineage and produce an explicit reconciliation report. If V1 also used weighted-average cost, document that as the established contract and keep FIFO as a separate, versioned accounting policy rather than changing old runs.

### Transaction and concurrency protections already present

- BUY and SELL fill application acquire SQLite `BEGIN IMMEDIATE` and re-read order and position state after acquiring the write lock.
- BUY/SELL fill rows have a database uniqueness constraint on `(order_id, bar_at)`.
- Partial SELL fee allocation is computed from the locked position row, avoiding concurrent stale-position allocation.
- Order event, fill, position, and cash-related updates are committed in the same transaction.
- Existing tests cover concurrent BUY partial fills, concurrent SELL partial fills, fill/cancel process races, rollback on event failure, and connection-restart recovery.

### Remaining gaps to close

- Duplicate-bar retries are rejected by validation/unique constraints, but callers do not receive a canonical idempotent replay response. Add explicit replay semantics without creating another fill or event.
- Duplicate BUY/SELL fill retries are now covered by regression tests and must leave fill count, position quantity, fee balance, PnL, and lifecycle events unchanged. The API still rejects the retry rather than returning a canonical idempotent replay response.
- Restart recovery is now covered after both BUY and partial SELL fills. Add equivalent restart tests after cancel/expire and after a triggered stop has partially executed.
- Manual Paper already has tests for full cancel, expiry idempotency, partial-fill cash reservation, partial SELL and FIFO stop-protection reduction. A new partial-BUY-then-cancel test verifies only the remaining cash reservation is released. Add process-level race and restart tests for these transitions.
- V2 external broker evidence has exact order/deal-to-fill lineage and ambiguous-match rejection tests. This is not yet an equivalent V1 Fusion Paper broker lineage integration; do not claim V1 external-order recovery parity.
- The current aggregate Fusion position model cannot support FIFO-lot reconciliation without a lot ledger. Design that migration only after the V1 data evidence is available.

## Safe implementation rule

Keep the current accounting behavior unchanged until V1 source/data comparison is complete. Repository extraction must not alter fill order, price, fees, PnL, cash, or historical replay output. Any future FIFO implementation must be explicit, versioned, and reconciled against old records.


## Historical V1 source verification (2026-12-16)

The pre-facade V1 implementation was retrieved from commit
`ed3bd0c51a88f3eab0922abbcc7e9a1798f04fff`, path
`backend/stock_analysis/fusion_live.py` (blob
`d1b2cb40075c16072b1c11dad53c5ccb7c5053da`). This is historical implementation
code, not the current compatibility facade.

That source confirms the same accounting contract now present in the active
Fusion Paper repository:

- Additional BUY fills update the aggregate entry price using
  `(old_price * old_qty + effective_price * quantity) / total_qty`.
- SELL fills allocate remaining aggregate entry fees pro rata:
  `entry_fee * sell_quantity / open_quantity`.
- Realized PnL is
  `(effective_exit_price - entry_price) * sell_quantity
  - allocated_entry_fee - exit_fee`.
- Remaining quantity and entry fee are reduced by the sold quantity and allocated
  fee respectively.

Therefore the historical V1 Fusion Paper implementation is also weighted-average
cost, not FIFO. The existing aggregate accounting semantics are confirmed as the
legacy contract. This does not establish the cost-basis policy of every other V1
ledger (notably the run-scoped `strategy_run_ledger`); those must be audited
separately before asserting system-wide V1 parity.

## Domain extraction

The pure weighted-average BUY and SELL calculations have been extracted to
`backend/domains/trading/fusion_paper_accounting.py`. The Infrastructure
repository delegates the accounting arithmetic to these functions while
retaining the SQLite transaction, locked-state reread, fill persistence,
position updates, and lifecycle event writes. This is a behavior-preserving
extraction; it does not introduce FIFO.

Unit tests were added in
`tests/test_fusion_paper_accounting_domain.py` for the historical weighted
average formula, proportional entry-fee allocation, realized PnL, remaining
quantity/fee, and oversell rejection. They have not yet been executed in a
local test environment; CI must be treated as unverified until a runner
actually starts and reports test steps.


## Canonical duplicate-fill replay and restart coverage (2026-12-16)

The Fusion fill ledger now persists a `result_json` snapshot on each newly
committed BUY/SELL fill. The schema migration adds the nullable column to
existing databases without rewriting historical fill rows.

For a repeated `(order_id, bar_at)` request:

- An exact match of stored price, actual capped quantity, fee, and slippage
  returns the original persisted result with `idempotent_replay=true`.
- A different economic payload using the same idempotency key is rejected as
  a conflict; it cannot create another fill or mutate the position/PnL.
- The replay check is performed both before ordinary validation (so a retry
  still works after the order has become filled) and again after
  `BEGIN IMMEDIATE` and the locked order reread (so concurrent retries cannot
  race into a second write).
- Legacy fills with no `result_json` remain replayable through a reconstructed
  response marked `legacy_result_reconstructed=true`; new fills return the
  exact original response snapshot.

Regression tests now assert exact BUY and SELL replay, conflicting payload
rejection, unchanged fill/event counts and position/PnL, plus Manual Paper
file-backed repository restart recovery after partial-BUY cancellation,
expiry, and a triggered stop's partial execution. The stop recovery test
continues the remaining stop quantity after constructing a fresh repository.

## External broker lineage status

The active V1 Fusion Paper schema still has no persisted external broker order
ID or external deal ID fields, and repository code search did not find a V1
Fusion mapping for those identifiers. V2 reconciliation lineage must not be
treated as V1 parity. A separate mapping/ledger migration is required before
V1 external broker recovery can be claimed.

## CI status for this change set

The push workflows for commit
`96ee31b4c74648cf4e96f6bd880cbd33bdcf63a7` completed with failure conclusions
for CI and Windows compatibility. Their jobs expose no step summaries, and
the GitHub job-log endpoint returned a missing log blob. Therefore no test
failure has been attributed to the code, but neither test success nor a
runner-start failure can be established from available evidence. These
changes remain unverified until tests execute in a working runner or local
environment.


Additional Manual Paper regression coverage now includes a separate-connection
race between partial BUY fill and cancellation. The invariant is that either
the fill commits before cancellation and only its remaining reservation is
released, or cancellation commits first and the fill is rejected; neither
ordering may leave frozen cash, duplicate quantity, or a resurrected order.
This is a thread/separate-connection SQLite race test, not yet a
multi-process test.


## Multi-process Manual Paper race coverage (2026-12-16)

A Windows-spawn-compatible regression test now exercises Manual Paper partial-BUY
fill racing cancellation in two independent processes and SQLite connections.
The test verifies the terminal order state, fill sum versus order filled quantity,
position quantity, available cash, and zero remaining frozen cash/reservations.
This supplements the existing separate-connection thread race test; it is
source-level coverage only until a runner executes it.

## CI runner availability (2026-12-16)

The push workflows for commit
`92232dc8bdcc618108495cb4ed1db49fa884ae97` concluded as failures. The GitHub
Actions job records show `runner_id=0`, an empty runner name, and
`steps=[]` for the Ubuntu backend, Ubuntu frontend, and Windows backend jobs.
The runs completed within seconds and produced no artifacts or job logs.
This is evidence that no runner/step execution was recorded for these jobs;
it is not evidence of a Python test failure, frontend build failure, or a
failure in the newly added test. Test execution remains unverified.


## V1 run-ledger broker evidence foundation (2026-12-16)

A separate Infrastructure repository now persists external broker evidence against
the V1 run-scoped ledger:
- Immutable broker-account + external-order mappings point to an existing
  `strategy_run_ledger_order` identified by the exact `run_id` and internal
  `order_id`.
- Immutable broker deal evidence is stored separately from internal
  `strategy_run_ledger_fill`; importing broker evidence never changes paper
  cash, positions, internal orders, or internal fills.
- A broker deal imported before its order mapping remains unassigned. Adding
  the exact mapping later links it on read without rewriting the raw evidence.
- Duplicate deal identity with an identical payload is idempotent; a changed
  raw payload under the same identity is rejected.
- Mapping and evidence rows are append-only, and schema creation uses the
  shared atomic SQLite schema-transaction helper.

Implementation:
`backend/infrastructure/repositories/strategy_run_external_broker.py`

Regression source:
`tests/test_strategy_run_external_broker_repository.py`

This is a V1 persistence foundation, **not yet full broker reconciliation parity**.
The next required layer is an Application service that normalizes broker exports,
compares external deals with internal run fills, rejects ambiguous or economically
inconsistent matches, and emits a reviewable variance report. The V1 run ledger's
aggregate position accounting and Fusion Paper accounting remain separate; this
work does not silently merge their cost-basis models or claim FIFO lineage.
The new tests have not been executed because the available Actions runs still
show no runner/step execution.


### V1 broker evidence repository wiring and concurrency (2026-12-16)

The V1 broker evidence repository is now exposed through
`backend/app/dependencies.py` and receives the active V1
`stock_analysis.store.connect` provider from the Composition Root. Its read
path also returns the mapped internal order's code, side, requested quantity,
filled quantity, and status so a later Application reconciliation use case can
validate order-level consistency.

A Windows-spawn-compatible two-process test now races duplicate imports of the
same broker deal. The expected outcome is exactly one insert, one idempotent
replay, and one immutable evidence row. This test is source-only until a runner
executes it.

Latest code-test commit:
`c7b8fd39167a6783069952159c3f7be00864f743`.

Its Ubuntu CI and Windows compatibility workflows were queued, then both
completed with failure conclusions. The job records again contain no step
details or log URLs; no test result can be inferred. The implementation and
new regression tests remain unverified pending actual execution.
