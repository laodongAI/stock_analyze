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


## V1 strategy migration manifest (read-only export, then guarded import)

V1 migration is a separate historical migration workflow; it is not the same as
editing a V2 strategy definition. The source database remains read-only. Before
any migration write, export and review a versioned JSON manifest containing all
enumerated source versions, source digests, rule mappings, historical record
digests, and conservative equivalence labels.

The exporter never writes to either database:

```powershell
python scripts/export_v1_strategy_migration_manifest.py `
  --v1-db data_cache/store.db `
  --v2-db data_cache/strategy_v2.db `
  --output strategy_data/migrations/v1-strategy-migration-manifest.json
```

Validate the generated file against
`strategy_data/migrations/v1-strategy-migration-manifest.schema.json`.
Review each `equivalence_label` and `rule_mappings`; the exporter deliberately
marks unproven behavior as “存在差异” or “暂不支持”, never as equivalent.

The migration runner requires this exact reviewed file and re-computes the
read-only V1 inventory immediately before writing. If the source inventory,
database path, or manifest digest differs, it stops before touching V2:

```powershell
python scripts/migrate_v1_to_v2.py `
  --v1-db data_cache/store.db `
  --v2-db data_cache/strategy_v2.db `
  --manifest-file strategy_data/migrations/v1-strategy-migration-manifest.json `
  --output data_cache/reports/v1-to-v2-migration-report.json `
  --dry-run
```

Only after the dry-run report and manifest have been reviewed should the same
command be run without `--dry-run`. The migration runner makes a verified V2
backup first, preserves the two database files separately, and keeps imported
legacy assets execution-blocked. The source database is opened in SQLite
read-only mode. A successful data archive is not proof of semantic equivalence
or V1/V2 execution parity.
