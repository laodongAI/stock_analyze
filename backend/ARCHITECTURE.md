# Backend Architecture

## Decision

The Python backend is a modular monolith. `backend/` is the only Python source root.
The architecture uses four explicit boundaries:

1. **API**: HTTP/WebSocket transport, request validation, response DTOs, authentication adapters and HTTP error mapping.
2. **Application**: use cases, orchestration, transactions, authorization policies and ports.
3. **Domain**: business rules and models, independent of FastAPI, SQL, Redis and external vendors.
4. **Infrastructure**: concrete persistence, market-data providers, cache, messaging, scheduling and observability adapters.

Dependencies point inward:

`api -> application -> domain`

`infrastructure -> application ports / domain`

The domain must never import API or infrastructure implementations. Application code must not import FastAPI request/response objects or concrete database clients.

## Target layout

```text
backend/
├── app/                         # process composition and startup only
│   ├── main.py                  # create_app() and ASGI app
│   ├── lifespan.py              # startup/shutdown orchestration
│   ├── worker_supervisor.py     # process worker ownership and rollback
│   ├── routers.py               # API router registration only
│   ├── dependencies.py          # process-level dependency wiring
│   └── settings.py              # backend settings composition
├── api/                         # transport adapters only
│   ├── v1/
│   │   ├── routers/             # HTTP endpoints grouped by capability
│   │   ├── schemas/             # request/response DTOs
│   │   └── dependencies.py
│   ├── auth/                    # HTTP authentication adapter
│   ├── websocket/               # WebSocket transport
│   └── errors.py                # domain/application -> HTTP mapping
├── application/                 # use cases and orchestration
│   ├── ports/                   # repository/provider/execution protocols
│   │   └── market_data.py       # normalized market-data provider contract
│   ├── commands/
│   ├── queries/                 # e.g. bond lifecycle evidence query
│   └── services/
├── domains/                     # business capabilities (modular monolith)
│   ├── market/                  # canonical indicators and market semantics
│   ├── bonds/                   # lifecycle, credit and exchange trading rules
│   ├── selection/
│   ├── strategy/                # strategy models and decision policies
│   ├── trading/
│   ├── backtest/
│   ├── simulation/
│   └── review/
├── infrastructure/              # implementations of application ports
│   ├── persistence/
│   ├── market_data/              # HTTP transport, source guard and providers
│   ├── cache/                    # Redis and indicator-result caches
│   ├── security/                 # DPAPI/local secret protection
│   ├── messaging/
│   ├── scheduler/
│   ├── external/
│   └── observability/             # logging and performance metrics
├── strategy_v2/                 # temporary bounded subsystem; migrate by layer
├── workers/                     # independent worker entrypoints
├── shared/                      # small, stable cross-cutting primitives
└── tests/                       # optional package-local tests; root tests remain valid
```

Root-level `main_fastapi.py` and `main.py` remain thin compatibility/CLI launchers. Runtime data such as `data_cache/`, `logs/` and `results/` stays outside the Python package tree.

## Immediate ownership changes

- `backend/app` becomes the sole owner of FastAPI construction, router registration and process lifecycle.
- `backend/api` becomes the sole owner of HTTP/WebSocket transport and authentication adapters.
- `backend/server` is not a permanent application layer. Its app assembly, auth and router code must be moved into `app` and `api`; any remaining `server` package is compatibility-only and must contain re-exports, not business logic.
- `backend/stock_analysis` is a legacy package, not a second architectural root. Move each module by business ownership into `domains`, `application` or `infrastructure`; retain temporary import shims only where required by tests or external scripts.
- `backend/strategy_v2` is not a peer architecture root. Its domain/application/infrastructure/API modules must be absorbed into the corresponding top-level layers, preserving public imports with temporary shims.

## Domain module template

Each domain owns its rules and domain models. It may expose application-facing services, but it must not own FastAPI routes or concrete SQL connections.

```text
domains/<capability>/
├── domain/                      # entities, value objects, policies, events
├── application/                 # capability-specific use cases, if needed
└── contracts.py                 # stable public contracts only
```

Do not create empty layers just to satisfy the template. A domain should contain only layers that have real responsibilities.

## Migration method

1. Freeze the target package contract and add import/dependency architecture tests.
2. Move FastAPI composition and lifecycle to `app`; move HTTP routers, schemas and auth adapters to `api`. Keep `server` shims only for compatibility.
3. Classify every `stock_analysis` module by responsibility before moving it. Do not move the entire package wholesale into `domains`.
4. Move SQL, Redis, provider SDKs, filesystem and scheduler implementations to `infrastructure`; define application ports before replacing direct dependencies.
5. Extract use cases from route handlers and legacy service modules into `application`.
6. Absorb `strategy_v2` by layer, preserving immutable strategy-version behavior and API compatibility.
7. Update launch scripts, tests, CI, packaging, imports and runtime paths together.
8. Remove compatibility shims and legacy directories only after full pytest, frontend build, API smoke tests, database migration checks and representative 10-bond selection/simulation evidence pass.

## Non-negotiable architecture rules

- No business logic in routers.
- No direct SQL or Redis access in API or domain code.
- No FastAPI imports in domain/application.
- No circular imports between domains; cross-domain calls go through application contracts.
- No generic `common.py` dumping ground. Shared code must be stable, small and genuinely cross-domain.
- No microservice split until independent deployment, scaling or failure isolation is demonstrated as necessary.
- Every move preserves data paths, database schemas, API contracts and strategy-version semantics unless a separately reviewed change explicitly alters them.
- A directory migration is not complete until static import checks and runtime tests pass on the actual supported Windows environment.


## Persistence transaction ownership

- Application use cases depend on Repository and Unit of Work Protocols; SQLite connection objects remain infrastructure details.
- Each SQLite Unit of Work owns one connection and one transaction, committing on successful exit and rolling back on exceptions.
- A Unit of Work is scoped to one physical database. The legacy `store.db` and V2 `strategy_v2.db` remain separate; no cross-file atomicity is assumed.
- Existing repositories retain their current transaction boundaries until a use case proves it needs a multi-repository atomic transaction. Do not retrofit a shared Unit of Work across ledger/order flows without failure-injection, concurrency and balance-invariant tests.


## Domain extraction status

Pure market indicators, convertible-bond risk/lifecycle/trading rules, V1 legacy strategy value objects, staged sell policy and intraday decision rules have begun moving into `domains/`. SQLite-backed lifecycle evidence retrieval remains in `application/queries/`. Compatibility imports remain under `stock_analysis`; these moves do not imply V1/V2 strategy parity or migration acceptance.
