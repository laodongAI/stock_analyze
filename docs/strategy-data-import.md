# Versioned strategy data files

Strategy definitions are database assets, but all reviewed definition changes
must enter through a version-controlled JSON data file and the dedicated importer.
Do not edit strategy rows with ad-hoc SQL or treat Python preset constants as the
authoritative editable catalog.

## File contract

The formal four-type catalog is `strategy_data/v2/catalog.json`. The machine-readable JSON Schema is `strategy_data/v2/strategy-data.schema.json`; the importer additionally performs semantic AST validation against the published node registry.

- `schema_version`: currently `1`.
- `namespace`: stable source namespace.
- `strategies`: list of stable `strategy_id`, name, one of selection/buy/sell/risk,
  optional description/metadata, and a typed expression AST.
- Expressions are statically checked against the published built-in node registry.
- The importer reserves `(namespace, strategy_id)` in a database uniqueness table in the same transaction as asset creation, preventing concurrent duplicate assets.
- Import reports include deterministic before/after namespace snapshots and verify every expected strategy content hash before recording success.
- A partially completed batch has no success receipt; rerunning it reconciles already-written strategies and resumes the remaining entries.
- The importer records a stable import identity in metadata, appends immutable
  versions when content changes, and stores an append-only receipt keyed by the
  source file SHA-256.
- Re-running the same file is a no-op. A changed file is reconciled by strategy
  identity; unchanged assets are not duplicated.
- Dry-run does not initialize or write the V2 database.

## Windows PowerShell

From the repository root:

```powershell
python scripts/import_strategy_data.py --file strategy_data/v2/strategies.json --v2-db data_cache/strategy_v2.db --dry-run
python scripts/import_strategy_data.py --file strategy_data/v2/strategies.json --v2-db data_cache/strategy_v2.db
```

The importer opens only the V2 database. It never opens or modifies V1
`data_cache/store.db`. Back up the V2 database before applying reviewed files.
The import receipt is recorded in `strategy_data_imports`.
