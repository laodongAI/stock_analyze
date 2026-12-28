# -*- coding: utf-8 -*-
"""Process-level worker supervisor and singleton ownership.

engine（AlertEngine）是全项目唯一的预警引擎实例：扫描线程、T+0 监控推送、
止损监控都经它去重推送——绝不允许第二个实例出现（双引擎 = 双份预警 + 独立
去重表）。单实例锁保证同一时刻只有一个服务进程持有它们。
"""
import os
import threading
import time
import uuid

# 仅装配后台线程所需的模块；cache/docstore/macro/strategy_lab 由各使用方自行导入
from stock_analysis import (bond_announcements, cb_events, data_scope, fusion_paper_engine, market_sync,
                            ops, selfopt, singleton, store, strategy_set_evolution, strategy_set_live,
                            strategy_set_presets, t0, terms)
from stock_analysis.alerts import AlertEngine
from stock_analysis.log import get_logger, setup_logging
from stock_analysis.trading import manager as trade_manager

log = get_logger("app")

# 全局唯一预警引擎（T+0 监控与止损监控共用其 push 去重通道）
engine = AlertEngine()

HOST = "127.0.0.1"
PORT = int(os.environ.get("SA_PORT", "8000"))
LOCK_PATH = os.path.join(store.CACHE_DIR, "app.pid")
_services_lock = threading.Lock()
_services_started = False
_checkpoint_stop = threading.Event()
_checkpoint_thread = None
_v2_paper_stop = threading.Event()
_v2_paper_thread = None
_cb5m_replay_stop = threading.Event()
_cb5m_replay_thread = None
_cb5m_replay_lock = threading.Lock()
STARTED_AT = time.time()


def _checkpoint_loop():
    """定期把 SQLite WAL 合并回主库（审计 B14）。"""
    while not _checkpoint_stop.wait(300):
        store.checkpoint()



def _start_cb5m_replay_worker() -> bool:
    """Start replay only when explicitly enabled and a verified provider is registered."""
    global _cb5m_replay_thread
    if os.environ.get("SA_CB5M_REPLAY_WORKER_ENABLED", "").strip().lower() not in {"1", "true", "yes"}:
        return False
    with _cb5m_replay_lock:
        if _cb5m_replay_thread is not None and _cb5m_replay_thread.is_alive():
            return False
        try:
            from backend.app.strategy_v2_composition import cb5m_provider_registry, cb5m_replay_scheduler
            registry = cb5m_provider_registry()
            provider = registry.get_provider()
            if provider is None:
                log.warning(
                    "CB5M replay worker not started: trusted Provider is UNKNOWN; "
                    "legacy V1 bars are not eligible for replay"
                )
                return False
            health = registry.health()
            if health.get("status") != "VERIFIED" or health.get("replay_worker_eligible") is not True:
                log.warning("CB5M replay worker not started: Provider health is not VERIFIED")
                return False
            worker_id = os.environ.get("SA_CB5M_REPLAY_WORKER_ID") or (
                f"cb5m-replay-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            )
            scheduler = cb5m_replay_scheduler()
            _cb5m_replay_stop.clear()
            thread = threading.Thread(
                target=scheduler.run_forever,
                kwargs={
                    "worker_id": worker_id,
                    "context_loader": provider.load_replay_context,
                    "stop_event": _cb5m_replay_stop,
                },
                daemon=True,
                name="cb5m-shadow-replay-worker",
            )
            thread.start()
            _cb5m_replay_thread = thread
            log.info("CB5M Shadow replay worker started: %s", worker_id)
            return True
        except Exception:
            # Research replay is optional; its startup failure must not take down
            # unrelated market sync, alerting, or paper services.
            log.exception("CB5M Shadow replay worker startup failed; worker remains stopped")
            return False


def _stop_cb5m_replay_worker(timeout: float = 10.0) -> bool:
    global _cb5m_replay_thread
    with _cb5m_replay_lock:
        if _cb5m_replay_thread is None:
            return True
        _cb5m_replay_stop.set()
        _cb5m_replay_thread.join(max(0.0, float(timeout)))
        stopped = not _cb5m_replay_thread.is_alive()
        if stopped:
            _cb5m_replay_thread = None
        return stopped


def cb5m_replay_worker_status() -> dict:
    from backend.app.strategy_v2_composition import cb5m_provider_registry
    health = cb5m_provider_registry().health()
    enabled = os.environ.get("SA_CB5M_REPLAY_WORKER_ENABLED", "").strip().lower() in {"1", "true", "yes"}
    with _cb5m_replay_lock:
        thread = _cb5m_replay_thread
        running = bool(thread is not None and thread.is_alive())
    if running:
        status = "RUNNING"
    elif not enabled:
        status = "DISABLED_BY_CONFIG"
    elif health.get("status") != "VERIFIED":
        status = "BLOCKED_PROVIDER_UNKNOWN"
    else:
        status = "STOPPED"
    return {
        "status": status,
        "enabled_by_config": enabled,
        "thread_alive": running,
        "stop_requested": _cb5m_replay_stop.is_set(),
        "provider": health,
        "execution_authorized": False,
    }


def _start_v2_paper_worker() -> bool:
    """Start the V2 Paper worker only when explicitly enabled by deployment config."""
    global _v2_paper_thread
    if os.environ.get("SA_V2_PAPER_WORKER_ENABLED", "").strip().lower() not in {"1", "true", "yes"}:
        return False
    if _v2_paper_thread is not None and _v2_paper_thread.is_alive():
        return False
    from backend.app.strategy_v2_composition import paper_worker
    worker_id = os.environ.get("SA_V2_PAPER_WORKER_ID") or (
        f"v2-paper-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    )
    worker = paper_worker(worker_id=worker_id)
    _v2_paper_stop.clear()
    _v2_paper_thread = threading.Thread(
        target=worker.run_forever, kwargs={"stop_event": _v2_paper_stop},
        daemon=True, name="strategy-v2-paper-worker",
    )
    _v2_paper_thread.start()
    log.info("Strategy V2 Paper Worker started: %s", worker_id)
    return True


def _stop_v2_paper_worker(timeout: float = 10.0) -> bool:
    global _v2_paper_thread
    if _v2_paper_thread is None:
        return True
    _v2_paper_stop.set()
    _v2_paper_thread.join(max(0.0, float(timeout)))
    stopped = not _v2_paper_thread.is_alive()
    if stopped:
        _v2_paper_thread = None
    return stopped


def start_background_services() -> bool:
    """启动后台服务；返回 True 表示本次 lifespan 获得服务所有权。

    已由其他调用方启动时返回 False，调用方不得在关闭时停止该组服务。
    启动中途失败时回滚本轮可停止的服务并重新抛出异常。
    """
    global _services_started, _checkpoint_thread
    from stock_analysis import em_sync
    with _services_lock:
        if _services_started:
            return False
        _services_started = True
    try:
        setup_logging()
        ops.start_supervisor()
        ops.ensure_services()
        threading.Thread(target=store.refresh_trading_calendar, daemon=True,
                         name="calendar").start()
        _checkpoint_stop.clear()
        _checkpoint_thread = threading.Thread(
            target=_checkpoint_loop, daemon=True, name="wal-checkpoint")
        _checkpoint_thread.start()
        terms.start_sync_thread()
        bond_announcements.start_sync_thread()
        # 转债事件证据采集（2026-12-14 数据源整合）：东财数据中心强赎/回售/退市
        # → bond_profile_event_history，交易日内每 6 小时一轮，幂等可重复。
        cb_events.start_sync_thread()
        selfopt.start_review_thread()
        t0.start_monitor(engine.push)
        market_sync.start_sync()
        # 数据范围维护独立线程执行，不阻塞行情同步循环。
        data_scope.start_data_scope_sync()
        # 需求3（2026-12-01）：持仓/资金每 1 分钟自动同步（交易时段内，零点击快速路径）
        em_sync.start_position_auto_sync()
        engine.start()
        # 传入平仓清理回调：已卖出转债的历史止损预警自动从预警流移除（2026-12-01）
        trade_manager.start_monitor(engine.push, engine.clear_alerts_for_closed_positions)
        fusion_paper_engine.paper_engine.start()
        # 策略集实时模拟（2026-12-04）：独立 rs_* 模拟账本，与融合策略模拟账本、实盘审批完全隔离
        strategy_set_presets.ensure_presets()
        strategy_set_live.live_engine.start()
        # 策略集自动迭代：交易日 15:20 复盘 → 候选 → 护栏 → 版本 → 实测晋升（只写 rs_*）
        strategy_set_evolution.start_thread()
        _start_v2_paper_worker()
        _start_cb5m_replay_worker()
        log.info("后台服务已启动：含融合策略模拟信号扫描引擎、策略集实时模拟引擎、策略集自动迭代线程")
        return True
    except Exception:
        log.exception("后台服务启动失败，回滚本轮可停止的后台服务")
        cb5m_replay_stopped = _stop_cb5m_replay_worker(10.0)
        v2_paper_stopped = _stop_v2_paper_worker(10.0)
        rollback = (
            cb5m_replay_stopped,
            v2_paper_stopped,
            strategy_set_evolution.stop_thread(),
            strategy_set_live.live_engine.stop(),
            fusion_paper_engine.paper_engine.stop(),
            market_sync.stop_sync(),
            data_scope.stop_data_scope_sync(),
            terms.stop_sync_thread(),
            bond_announcements.stop_sync_thread(),
            cb_events.stop_sync_thread(),
            selfopt.stop_review_thread(),
            t0.stop_monitor(),
            engine.stop(),
            trade_manager.stop_monitor(),
            em_sync.stop_position_auto_sync(),
            ops.stop_supervisor(),
        )
        _checkpoint_stop.set()
        checkpoint_stopped = True
        if _checkpoint_thread is not None:
            _checkpoint_thread.join(10.0)
            checkpoint_stopped = not _checkpoint_thread.is_alive()
            if checkpoint_stopped:
                _checkpoint_thread = None
        with _services_lock:
            _services_started = not (all(rollback) and checkpoint_stopped)
        raise


def stop_background_services(timeout: float = 10.0) -> dict:
    """停止模拟扫描、行情同步和WAL维护线程；超时明确报告，不伪报完成。"""
    global _services_started, _checkpoint_thread
    with _services_lock:
        if not _services_started:
            # 允许重复停止；不会创建或影响新的后台服务实例。
            pass
    cb5m_replay_stopped = _stop_cb5m_replay_worker(timeout)
    v2_paper_stopped = _stop_v2_paper_worker(timeout)
    evolution_stopped = strategy_set_evolution.stop_thread(timeout)
    sets_stopped = strategy_set_live.live_engine.stop(timeout)
    paper_stopped = fusion_paper_engine.paper_engine.stop(timeout)
    market_stopped = market_sync.stop_sync(timeout)
    scope_status = data_scope.stop_data_scope_sync(timeout)
    scope_stopped = bool(scope_status.get("stopped"))
    terms_stopped = terms.stop_sync_thread(timeout)
    announcements_stopped = bond_announcements.stop_sync_thread(timeout)
    cb_events_stopped = cb_events.stop_sync_thread(timeout)
    selfopt_stopped = selfopt.stop_review_thread(timeout)
    t0_stopped = t0.stop_monitor(timeout)
    alert_stopped = engine.stop(timeout)
    trade_stopped = trade_manager.stop_monitor(timeout)
    # 需求3：持仓自动同步线程（daemon，join 超时不阻塞退出流程）
    from stock_analysis import em_sync
    em_sync_stopped = em_sync.stop_position_auto_sync(min(timeout, 5.0))
    supervisor_stopped = ops.stop_supervisor(timeout)
    _checkpoint_stop.set()
    checkpoint_stopped = True
    if _checkpoint_thread is not None:
        _checkpoint_thread.join(max(0.0, float(timeout)))
        checkpoint_stopped = not _checkpoint_thread.is_alive()
        if checkpoint_stopped:
            _checkpoint_thread = None
    all_stopped = all((cb5m_replay_stopped, v2_paper_stopped, evolution_stopped, sets_stopped, paper_stopped, market_stopped,
                       scope_stopped, terms_stopped, announcements_stopped, cb_events_stopped,
                       selfopt_stopped, t0_stopped, alert_stopped, trade_stopped,
                       em_sync_stopped, supervisor_stopped, checkpoint_stopped))
    with _services_lock:
        _services_started = not all_stopped
    result = {"cb5m_replay_worker_stopped": cb5m_replay_stopped,
              "cb5m_replay_worker": cb5m_replay_worker_status(),
              "v2_paper_worker_stopped": v2_paper_stopped,
              "paper_engine_stopped": paper_stopped,
              "strategy_set_engine_stopped": sets_stopped,
              "strategy_set_evolution_stopped": evolution_stopped,
              "market_sync_stopped": market_stopped,
              "em_position_auto_sync_stopped": em_sync_stopped,
              "data_scope_sync_stopped": scope_stopped,
              "terms_stopped": terms_stopped,
              "announcements_stopped": announcements_stopped,
              "cb_events_stopped": cb_events_stopped,
              "selfopt_stopped": selfopt_stopped,
              "supervisor_stopped": supervisor_stopped,
              "t0_stopped": t0_stopped,
              "alert_engine_stopped": alert_stopped,
              "trade_stoploss_monitor_stopped": trade_stopped,
              "checkpoint_stopped": checkpoint_stopped,
              "all_stopped": all_stopped}
    if not all_stopped:
        log.error("后台服务停止不完整：%s", result)
    else:
        log.info("可控后台服务已停止：%s", result)
    return result

def main() -> None:
    """命令行入口：单实例锁 → 后台服务 → uvicorn。"""
    try:
        singleton.acquire(LOCK_PATH)
    except singleton.AlreadyRunningError as exc:
        log.error("启动失败：%s", exc)
        raise SystemExit(1) from exc  # B904：保留锁冲突的异常链便于排障
    try:
        import uvicorn
        from .main import app
        log.info("可转债预警系统启动(FastAPI): http://%s:%s", HOST, PORT)
        # ASGI lifespan now owns service startup/shutdown. Keep the process lock
        # here, but do not start the workers before the server enters lifespan.
        uvicorn.run(app, host=HOST, port=PORT, workers=1, log_config=None)
    finally:
        # The ASGI lifespan is the single owner of worker shutdown. Calling the
        # supervisor here as well would execute every stop hook twice.
        singleton.release()
