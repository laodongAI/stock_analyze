# Strategy V2 Windows verification

Run this from a Windows 11 PowerShell terminal after activating the project's Python/conda environment and installing frontend dependencies.

## Prerequisites

- Python 3.11 (same major/minor as CI).
- Project backend dependencies installed in the active environment.
- Node.js 22 and pnpm 9.
- Frontend dependencies already installed from `frontend/pnpm-lock.yaml` with `pnpm install --frozen-lockfile`.

## Run

From the repository root:

```powershell
.scripts\verify_strategy_v2.ps1
```

To run backend tests only:

```powershell
.scripts\verify_strategy_v2.ps1 -SkipFrontend
```

The script runs `python -m pytest -q tests/strategy_v2` and then `pnpm run build` in `frontend`. It stops at the first failure and returns a non-zero exit code.

## Data safety

- The script redirects `STRATEGY_V2_DB_PATH` to a uniquely named temporary database under the Windows TEMP directory.
- It removes that temporary database and its SQLite sidecar files after completion.
- It snapshots the presence, file size, and last-write time of V1 `store.db`, `store.db-wal`, and `store.db-shm`; it fails if any of these change during verification.
- It does not set a writable path to V1 `data_cache/store.db`; V1 market data remains read-only.
- It does not start FastAPI, Redis, broker connectivity, or any real-money order flow.

## Acceptance evidence to retain

For a Windows acceptance record, capture:

1. PowerShell command and active Python version.
2. Full pytest summary, including passed/failed/skipped counts.
3. Frontend build exit code and final build summary.
4. Git branch and HEAD SHA used for the run.
5. Confirmation that V1 `data_cache/store.db` file size and modification time did not change.

A green local script is necessary but not sufficient: browser E2E, real V1 database preflight, real historical backtest, report/run/ledger consistency, and V1/V2 same-window comparison are separate acceptance gates.
