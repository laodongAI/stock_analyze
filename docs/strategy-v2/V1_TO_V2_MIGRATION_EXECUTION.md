# V1 -> V2 strategy migration execution

This runbook operates on the two existing SQLite files and never merges them.

## Preconditions

1. Update the local checkout to the latest main.
2. Stop the FastAPI process and any worker that writes to either SQLite database.
3. Confirm the configured files are the existing production files:
   - V1 source: data_cache/store.db
   - V2 target: data_cache/strategy_v2.db
4. Do not use data_cache/stock_analysis.db (the previously inspected file was empty).
5. Keep both database files and their WAL/SHM companions intact.

The migration opens V1 through a read-only connection. Before the first V2 write it creates a SQLite online backup of V2 and verifies that backup with PRAGMA integrity_check. It refuses to overwrite an existing backup.

## Local Windows / PowerShell procedure

Run from E:\stock-analysis:

~~~powershell
git switch main
git pull --ff-only origin main

python -m pytest `
  tests/strategy_v2/test_v1_migration_cli.py `
  tests/strategy_v2/test_v1_migration_runner.py `
  tests/strategy_v2/test_v1_migration_audit.py `
  tests/strategy_v2/test_v1_historical_reference_migration.py `
  tests/strategy_v2/test_v1_migration_repository.py `
  tests/strategy_v2/test_v1_fusion_migration.py `
  tests/strategy_v2/test_v1_native_migration.py `
  tests/strategy_v2/test_v1_paper_preset_migration.py `
  tests/strategy_v2/test_v1_strategy_lab_migration.py `
  tests/strategy_v2/test_rs_native_ledger_mapping.py `
  tests/strategy_v2/test_full_replay_parity.py `
  tests/strategy_v2/test_same_input_replay.py `
  tests/strategy_v2/test_production_replay_adapters.py `
  tests/strategy_v2/test_execution_and_paper_ledger.py

if ($LASTEXITCODE -ne 0) { throw "Migration tests failed; do not migrate the databases." }

python scripts/audit_rs_native_ledger_mapping.py `
  --v1-db "E:\\stock-analysis\\data_cache\\store.db" `
  --v2-db "E:\\stock-analysis\\data_cache\\strategy_v2.db" `
  --output "E:\\stock-analysis\\data_cache\\rs_native_ledger_mapping.json"

$rsMappingExit = $LASTEXITCODE
Write-Host "RS mapping audit exit code: $rsMappingExit"
Write-Host "RS mapping report: data_cache\\rs_native_ledger_mapping.json"

python scripts/migrate_v1_to_v2.py `
  --v1-db "E:\stock-analysis\data_cache\store.db" `
  --v2-db "E:\stock-analysis\data_cache\strategy_v2.db" `
  --output "E:\stock-analysis\data_cache\v1_to_v2_migration_preflight.json" `
  --dry-run

if ($LASTEXITCODE -ne 0) { throw "Migration preflight failed." }

python scripts/migrate_v1_to_v2.py `
  --v1-db "E:\stock-analysis\data_cache\store.db" `
  --v2-db "E:\stock-analysis\data_cache\strategy_v2.db" `
  --output "E:\stock-analysis\data_cache\v1_to_v2_migration_report.json" `
  *> "E:\stock-analysis\data_cache\v1_to_v2_migration_console.log"

$migrationExit = $LASTEXITCODE
Write-Host "Migration exit code: $migrationExit"
Write-Host "Report: data_cache\v1_to_v2_migration_report.json"
Write-Host "Console log: data_cache\v1_to_v2_migration_console.log"
~~~

## Exit codes

- 0: preflight/dry-run completed. This is not a migration acceptance result.
- 2: migration ran and its report was written, but one or more acceptance gates remain pending. This is expected until historical relationships, rule semantics and V1/V2 execution parity are proven.
- 3: migration failed or an integrity/precondition check failed. Inspect the JSON report and console log before retrying.

The V2 backup is named strategy_v2.db.pre-v1-migration-<UTC timestamp>.bak beside the target, unless --backup is supplied.

## What this migration does and does not claim

The ordered runner imports legacy strategy definitions into V2 in an execution-blocked state, preserves V1 historical rows in the immutable v1_history_records archive, records explicit strategy-version links, and writes per-source digests/statuses to v1_migration_manifest. It also verifies each archived payload digest and checks that history links and trade edges point to archived records. RS-ledger history is resolved only against StrategySet sources, so a coincidentally matching Fusion/Paper strategy ID cannot silently capture an RS record. Strategy Lab event definitions remain research-only; they are not converted into order-generating strategies.

Migration data acceptance now requires all source manifests and history rows to reconcile, archived payload digests to match, no orphan history links/edges, and all explicit historical strategy/trade relationships to resolve. A clean SQLite integrity check alone is not sufficient.

The read-only RS mapping audit writes rs_native_ledger_mapping.json and exits 2 while native table mappings are not schema-ready. It does not modify either database. It reports exact source/target columns, missing account/order/fill/position provenance, row-level fill-to-order links, and whether V2's immutable sequenced fill stream supports FIFO reconstruction. A schema candidate is not semantic acceptance.

Archived historical rows are not automatically equivalent to native V2 trading records. In particular, a raw rs_order or rs_fill archive row is not evidence that V2 paper_orders or paper_fills has been reconstructed with equivalent lifecycle, cash, fee and FIFO semantics. rs_fill.trade_id is not treated as an order ID; each fill must carry an explicit order_id or a detail_json.order_id that resolves to an actual rs_order row. A completed rs_trade is retained as a round-trip research record, not synthesized into an order or fill. V2 does not persist a mutable acquisition-lot table in paper_positions; it reconstructs FIFO closed/open lots from immutable paper_fills ordered by persisted execution_sequence through trade_reconstructor.rebuild_round_trips(). The paper_positions.average_price remains an aggregate display/risk field and must not be treated as the FIFO realized-cost basis. Full replay parity now requires the production V2 runner's FIFO reconstruction and verifies the chronological FIFO allocation, every entry/exit fill ID and quantity, allocated entry/exit fees, realized PnL, and remaining open-lot cost against the ordered fill stream. The report therefore keeps full product acceptance false and execution disabled until those mappings and the V1/V2 replay parity checks are completed.

Never delete or modify V1 source rows as part of this procedure. Do not merge the two databases. Keep the generated JSON report and V2 backup for reconciliation.
