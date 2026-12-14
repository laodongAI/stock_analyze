# Backend

`backend/` is the only Python source root. The target is a modular monolith with explicit API, application, domain and infrastructure boundaries. See [ARCHITECTURE.md](ARCHITECTURE.md) for the approved target layout, dependency rules and migration sequence.

## Current repository state

The repository is in the middle of a source-root migration:

- `backend/server/` currently contains FastAPI composition, lifecycle, authentication and HTTP routers. These responsibilities are assigned to `backend/app/` and `backend/api/` respectively; `server` is not an approved permanent architecture layer.
- `backend/stock_analysis/` contains legacy mixed-responsibility modules. It must be classified module-by-module into `domains/`, `application/` and `infrastructure/`; it must not be moved wholesale into one layer.
- `backend/strategy_v2/` already has domain/application/infrastructure/API subpackages. It is a migration source, not a permanent parallel architecture root; its code will be absorbed into the matching top-level layers while preserving public contracts.
- Root `main_fastapi.py` and `main.py` remain thin launchers/CLI entrypoints. Runtime state (`data_cache/`, `logs/`, `results/`) remains at repository root.

The immediate target is to establish `backend/app` as the only process composition layer and `backend/api` as the only transport layer. Compatibility imports may temporarily remain, but must contain no business logic and must have an explicit removal condition.

## Development rules

- Dependency direction: `api -> application -> domain`; `infrastructure -> application ports/domain`.
- Domain and application code must not depend on FastAPI, SQLite/Redis clients, provider SDKs or filesystem layout.
- Routers validate/translate transport data and call application use cases; they do not implement business workflows.
- SQL, Redis, external market-data clients, scheduling and filesystem adapters belong in infrastructure.
- Preserve API behavior, data paths, database schemas and strategy-version immutability during structural moves.
- Do not declare migration complete until full backend tests, frontend build, API smoke tests, migration checks and representative business-flow evidence pass.

## Existing V2 strategy capabilities

The existing `strategy_v2` package currently provides versioned strategy nodes/features/operators, AST validation, immutable asset versions and SQLite persistence. Its detailed current API and constraints are documented in its package README. The target is to preserve those contracts while relocating code by architectural layer.
