# Backend

`backend/` is the only Python source root. The target is a modular monolith with explicit API, application, domain and infrastructure boundaries. See [ARCHITECTURE.md](ARCHITECTURE.md) for the approved target layout, dependency rules and migration sequence.

## Current repository state

The repository is in the middle of a source-root migration:

- `backend/app/` now owns FastAPI composition, middleware, router registration, settings and ASGI lifespan. `backend/api/auth/` owns the canonical local authentication adapter, `backend/api/responses.py` owns HTTP response helpers, and `backend/api/v1/helpers.py` owns request/chart helpers. All 14 HTTP router implementations, including Strategy V2, have been moved to `backend/api/v1/routers/`; `backend/server/routers/` and `backend/strategy_v2/api/router.py` retain compatibility facades while old imports are retired.
- `backend/stock_analysis/` contains legacy mixed-responsibility modules. It must be classified module-by-module into `domains/`, `application/` and `infrastructure/`; it must not be moved wholesale into one layer.
- `backend/strategy_v2/` already has domain/application/infrastructure/API subpackages. It is a migration source, not a permanent parallel architecture root; its code will be absorbed into the matching top-level layers while preserving public contracts.
- Root `main_fastapi.py` and `main.py` remain thin launchers/CLI entrypoints. Runtime state (`data_cache/`, `logs/`, `results/`) remains at repository root.

The application-composition extraction has started: `backend/app/` now owns the ASGI factory, middleware registration, router registration, filesystem settings and lifespan adapter. `backend/server/app.py` is a compatibility re-export, and `backend/server/state.py` remains the temporary service-supervisor boundary. `backend/api/` has not yet been extracted. This first P1 slice is committed but is **not verified** because GitHub Actions jobs are still failing before runner allocation (`runner_id=0`, no steps). Do not remove the compatibility package or claim lifecycle parity until a real test run passes.

## Development rules

- Dependency direction: `api -> application -> domain`; `infrastructure -> application ports/domain`.
- Domain and application code must not depend on FastAPI, SQLite/Redis clients, provider SDKs or filesystem layout.
- Routers validate/translate transport data and call application use cases; they do not implement business workflows.
- SQL, Redis, external market-data clients, scheduling and filesystem adapters belong in infrastructure.
- Preserve API behavior, data paths, database schemas and strategy-version immutability during structural moves.
- Do not declare migration complete until full backend tests, frontend build, API smoke tests, migration checks and representative business-flow evidence pass.

## Existing V2 strategy capabilities

The existing `strategy_v2` package currently provides versioned strategy nodes/features/operators, AST validation, immutable asset versions and SQLite persistence. Its detailed current API and constraints are documented in its package README. The target is to preserve those contracts while relocating code by architectural layer.


## Inventories

- [HTTP route inventory](inventory/http_routes.json) — 322 statically declared routes across 14 router modules; a pytest check detects drift and duplicates.
- [Persistence inventory](inventory/persistence.md) — current SQLite/MongoDB/Redis ownership and table groups.
- `scripts/audit_backend_imports.py` — static AST import graph and transitional dependency report.
- `scripts/audit_backend_persistence.py` — read-only live SQLite schema inventory.
- [Worker inventory](inventory/workers.md) — background workers, shutdown ownership and known lifecycle risks.
- [Migration inventory](MIGRATION_INVENTORY.md) — phased status and acceptance gates.
