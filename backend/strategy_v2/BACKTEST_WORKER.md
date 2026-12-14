# Strategy V2 durable backtest worker

The approved-snapshot backtest endpoint stores a durable job in
`STRATEGY_V2_DB_PATH` and returns immediately. A separate worker process
executes the job. The API process does not own the worker lifecycle.

## Windows / PowerShell

Start the API in one terminal as usual. Start one or more workers in separate
terminals from the repository root:

```powershell
$env:STRATEGY_V2_DB_PATH = "data_cache/strategy_v2.db"
$env:V1_MARKET_DB_PATH = "data_cache/store.db"
python -m backend.strategy_v2.application.backtest_worker --worker-id "worker-01"
```

For a single claim-and-exit smoke test:

```powershell
python -m backend.strategy_v2.application.backtest_worker --worker-id "worker-smoke" --once
```

The worker polls the durable SQLite queue, atomically claims one job, renews its
lease while the server-owned backtest service runs, and writes a terminal job
state. The service and bar-by-bar runner also check the lease at execution
checkpoints; a worker that loses its lease must stop before proceeding to the
next bar or committing the terminal run state. If a worker process exits
unexpectedly, the job becomes claimable after its lease expires. The maximum
attempt count is bounded in the job row.

## API contract

- `POST /api/v2/strategy/backtests/jobs` returns HTTP 202 and accepts either an
  approved `snapshot_id` or a `suite_id + suite_version` research request, plus
  a client-generated `idempotency_key`. Research snapshots are frozen
  idempotently per immutable suite version before the queue row is committed.
- `GET /api/v2/strategy/backtests/jobs/{job_id}` returns current queue state.
- `GET /api/v2/strategy/backtests/jobs/{job_id}/events` returns append-only
  lifecycle events.
- The job ID is also the run ID, so a browser refresh can recover the job using
  the existing run-ID input.
- Both approved and research backtests now use the durable queue. Research
  snapshots are historical-research-only and do not grant paper/live execution
  approval.

## Recovery safety

A worker never blindly replays a run that already exists in a non-terminal
state. If a process fails after the run is created but before the job is
acknowledged, the worker reconciles terminal runs; an incomplete run is marked
non-retryable for manual inspection. This deliberately prefers preventing
duplicate paper-account side effects over automatic replay.

The queue does not place real orders. Do not treat a successful job submission
as evidence that a worker is installed or running. Verify the worker process,
job events, persisted run, report, and ledger reconciliation separately.
