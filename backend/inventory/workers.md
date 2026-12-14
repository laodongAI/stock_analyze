# Background worker and lifecycle inventory

> Snapshot: 2026-12-14, branch `main`
> Source of truth inspected: `backend/app/worker_supervisor.py`, `backend/app/lifespan.py`, `backend/stock_analysis/ops.py` and worker start/stop implementations.

## 1. Current application supervisor

`app.worker_supervisor.start_background_services()` is the canonical process-level orchestration boundary. `server.state` is now a compatibility facade. It starts the following work:

| Worker/service | Start operation | Stop operation | Lifecycle notes |
|---|---|---|---|
| Redis/Mongo service supervisor | `ops.start_supervisor()` | `ops.stop_supervisor()` (new) | Periodically checks/restarts external local services. Previously had no stop event and used unconditional sleep. |
| Service preflight | `ops.ensure_services()` | External services remain managed services | Startup readiness check; does not itself create a Python worker. |
| Trading calendar refresh | daemon thread calling `store.refresh_trading_calendar` | One-shot thread; no retained handle | Must remain bounded and daemonized. |
| SQLite WAL checkpoint | `wal-checkpoint` thread | `_checkpoint_stop` + join | Periodic `store.checkpoint()`. |
| Terms sync | `terms.start_sync_thread()` | `terms.stop_sync_thread()` | Idempotent worker. |
| Bond announcements | `bond_announcements.start_sync_thread()` | `bond_announcements.stop_sync_thread()` | Announcement ingestion and review queue. |
| CB lifecycle evidence | `cb_events.start_sync_thread()` | `cb_events.stop_sync_thread()` | Six-hour event evidence collection. |
| Self-optimization review | `selfopt.start_review_thread()` | `selfopt.stop_review_thread()` | Background strategy review. |
| T+0 monitor | `t0.start_monitor(engine.push)` | `t0.stop_monitor()` | Shares singleton alert engine. |
| Market sync | `market_sync.start_sync()` | `market_sync.stop_sync()` | Market data synchronization. |
| Data-scope sync | `data_scope.start_data_scope_sync()` | `data_scope.stop_data_scope_sync()` | Scope maintenance. |
| EastMoney position auto-sync | `em_sync.start_position_auto_sync()` | `em_sync.stop_position_auto_sync()` | Read-only OCR/sync worker; no order placement. |
| Alert engine | `engine.start()` | `engine.stop()` | Single process-wide instance. |
| Trade stop-loss monitor | `trade_manager.start_monitor(...)` | `trade_manager.stop_monitor()` | Uses alert engine push/closed-position callback. |
| Fusion paper engine | `paper_engine.start()` | `paper_engine.stop()` | Separate paper trading engine. |
| Strategy-set live engine | `live_engine.start()` | `live_engine.stop()` | Separate `rs_*` ledger/runtime. |
| Strategy-set evolution | `strategy_set_evolution.start_thread()` | `strategy_set_evolution.stop_thread()` | Review/guard/version iteration worker. |

The preset initializer `strategy_set_presets.ensure_presets()` is startup initialization, not a persistent worker.

## 2. Lifecycle defects found and corrected in this slice

- ASGI lifespan is now the sole worker shutdown owner. The command-line launcher no longer calls `stop_background_services()` a second time after Uvicorn shutdown.
- `ops` supervisor previously ran an infinite loop with `time.sleep` and no stop API. It now waits on a stop event and exposes `stop_supervisor(timeout)`.
- `cb_events` was started but omitted from normal application shutdown and the aggregate `all_stopped` result. It is now stopped and reported.
- EastMoney position auto-sync was already stopped on normal shutdown but was missing from partial-start rollback. It is now included.
- The ops supervisor is now stopped during both partial-start rollback and normal shutdown.
- Added focused tests for ASGI single-owner lifecycle, CB event thread stop/restart and ops supervisor stop/restart.

These are source changes only; they remain unverified until tests execute on a real runner.

## 3. Remaining lifecycle concerns

- Worker startup is a long sequential function with a manually maintained rollback tuple. This is fragile when a new worker is added. P1 should replace it with a typed worker registry/lifecycle coordinator that records successful starts and unwinds them in reverse order.
- A worker returning `False` may mean "already running" rather than "failed to start"; rollback must distinguish ownership of pre-existing workers from workers started by the current lifespan.
- Shutdown results need a structured health report with timeout/failure reason per worker, not only booleans.
- Process lock ownership must remain outside ASGI lifespan and be released even if startup fails. Multiple Uvicorn workers remain prohibited while process-global engines are used.
- Startup must be idempotent under repeated lifespan entry in tests and development reload scenarios.
- Calendar refresh is fire-and-forget and has no retained thread handle; verify it cannot outlive shutdown in a non-daemon future implementation.

## 4. Required P1 lifecycle tests

- Each worker start/stop is called exactly once per lifespan.
- Failure injected after every startup stage unwinds only resources started by that stage, in reverse order.
- Existing worker already running before lifespan is not accidentally stopped by that lifespan.
- Shutdown timeout is surfaced and prevents `all_stopped=true`.
- Repeated start/stop and start-failure/retry cycles leave no duplicate threads.
- Process lock is released after normal shutdown and startup exception.


## 5. Canonical application ownership

The process-level supervisor implementation lives in `backend/app/worker_supervisor.py`. The legacy `backend/server/state.py` module aliases that canonical module. `backend/app/lifespan.py` calls the canonical supervisor directly, and the CLI launcher compatibility path resolves to `app.worker_supervisor.main()`, which imports the canonical ASGI app from `app.main`. Tests cover the legacy state facade and root `main_fastapi.py` entrypoint mapping.


## 6. Lifespan ownership guard

`start_background_services()` now returns a boolean ownership result: `True` only when this invocation transitioned the process supervisor from stopped to started; `False` when the worker set was already active. `app.lifespan` calls shutdown only when it received ownership. This prevents an ASGI lifespan that did not start a pre-existing worker set from shutting that set down. The behavior has a focused test, pending execution on a real runner.
