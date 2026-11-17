# -*- coding: utf-8 -*-
"""进程级单例与生命周期（原 Flask app.py 的启动段平移）。

engine（AlertEngine）是全项目唯一的预警引擎实例：扫描线程、T+0 监控推送、
止损监控都经它去重推送——绝不允许第二个实例出现（双引擎 = 双份预警 + 独立
去重表）。单实例锁保证同一时刻只有一个服务进程持有它们。
"""
import os
import threading
import time

from .responses import err  # noqa: F401  (router 统一从这里取响应工具)
# 仅装配后台线程所需的模块；cache/docstore/macro/strategy_lab 由各使用方自行导入
from stock_analysis import market_sync, ops, selfopt, singleton, store, t0, terms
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
STARTED_AT = time.time()


def _checkpoint_loop():
    """定期把 SQLite WAL 合并回主库（审计 B14）。"""
    while True:
        time.sleep(300)
        store.checkpoint()


def start_background_services() -> None:
    """启动全部后台线程（幂等）。必须由入口显式调用。"""
    global _services_started
    with _services_lock:
        if _services_started:
            return
        _services_started = True
    setup_logging()
    ops.start_supervisor()
    ops.ensure_services()
    threading.Thread(target=store.refresh_trading_calendar, daemon=True,
                     name="calendar").start()
    threading.Thread(target=_checkpoint_loop, daemon=True, name="wal-checkpoint").start()
    terms.start_sync_thread()      # 条款层数据每日同步
    selfopt.start_review_thread()  # T+0 变体自我优化：每日收盘复盘+滚动评分
    t0.start_monitor(engine.push)  # T+0 拐点监控
    market_sync.start_sync()       # 全市场行情 10 秒同步（追加落 market_tick，写穿 TTL 缓存）
    engine.start()
    trade_manager.start_monitor(engine.push)
    log.info("后台服务已启动：服务巡检 / 预警扫描 / 持仓止损监控 / 条款同步 / T+0 监控 / 自我优化 / 10秒行情同步")


def main() -> None:
    """命令行入口：单实例锁 → 后台服务 → uvicorn。"""
    try:
        singleton.acquire(LOCK_PATH)
    except singleton.AlreadyRunningError as exc:
        log.error("启动失败：%s", exc)
        raise SystemExit(1) from exc  # B904：保留锁冲突的异常链便于排障
    try:
        start_background_services()
        import uvicorn
        from .app import app
        log.info("可转债预警系统启动(FastAPI): http://%s:%s", HOST, PORT)
        uvicorn.run(app, host=HOST, port=PORT, workers=1, log_config=None)
    finally:
        singleton.release()
