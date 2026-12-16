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
