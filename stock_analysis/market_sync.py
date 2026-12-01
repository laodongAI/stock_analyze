# -*- coding: utf-8 -*-
"""全市场行情 10 秒同步线程（用户 2026-11-17）。

机制（替代「按需拉取」的被动同步）：
  - 交易时段每 10 秒主动拉一次东财比价表（全市场转债 + 正股行情，一次拿全）；
  - 以同步时间戳**追加**落 SQLite market_tick（只增不改，历史可回溯）；
  - 同一轮写穿 TTL 缓存：/api/bonds、/api/quad*、预警扫描等所有读者自动获得
    ≤10s 新鲜数据——K 线/列表与同步从此同源同频（此前 comparison TTL 60s、
    spot TTL 15s、quad 响应缓存 10s 各自为政）；
  - 数据保留：最少 TICK_RETAIN_DAYS(100) 天；更早的由 prune_market_tick 每天清一次
    （非交易时段执行，不抢盘中 IO）；
  - 降级保护：比价表连续失败走降级副本时（距上次真实网络成功 > STALE_SKIP_SEC）
    本轮不追加，避免同一份旧数据以新时间戳反复落库；
  - 盘后补采（2026-11-19）：交易日 15:00 后每开机日尝试一次——盘中线程没跑时
    晚上开机也能补到当日收盘（东财列表盘后被拒时 fetch_comparison 内部走新浪兜底）。
"""
import threading
import time
from datetime import datetime

from . import store
from .bonds import (comparison_last_ok_age, fetch_comparison,
                    record_spot_prices)
from .log import get_logger
from .performance import timed
from .store import is_trading_day, is_trading_time

log = get_logger("market_sync")

SYNC_INTERVAL = 10     # 交易时段同步周期（秒）
IDLE_INTERVAL = 30     # 非交易时段空转周期（秒）
STALE_SKIP_SEC = 20    # 距上次真实网络成功超过该秒数 → 本轮跳过落库


class MarketTickSync:
    """全市场 tick 同步器（进程内单例，start() 幂等）。"""

    def __init__(self):
        self._thread = None
        self.last_ts = None        # 最近一次成功落库的时间戳
        self.last_rows = 0         # 最近一轮落库行数
        self.total_rows = 0        # 累计落库行数（含重启前，从 sync_state 恢复）
        self.error = None
        self._stop_event = threading.Event()

    def start(self):
        """启动同步线程（幂等）；首次启动恢复历史累计数。"""
        state = store.load_sync_state("market_tick")
        if state:
            self.total_rows = int(state.get("total_rows", 0))
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="market-tick-sync")
        self._thread.start()
        log.info("全市场行情同步线程已启动：交易时段每 %d 秒一轮，追加落 market_tick，"
                 "保留最少 %d 天", SYNC_INTERVAL, store.TICK_RETAIN_DAYS)
        return True

    def stop(self, timeout: float = 10.0) -> bool:
        """请求停止并等待线程退出；超时返回False，不伪报停止成功。"""
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            self._thread = None
        return stopped

    @timed("market.sync_once")
    def sync_once(self) -> int:
        """拉一轮全市场行情并追加落库（写穿 TTL 缓存）。返回落库行数。"""
        df = fetch_comparison(force=True)
        age = comparison_last_ok_age()
        if age is None or age > STALE_SKIP_SEC:
            # 降级副本：本轮结果与上轮同源，追加只会制造重复时间戳的旧数据
            log.warning("比价表 %.0fs 无真实网络成功，本轮跳过 tick 落库（降级副本不追加）",
                        age or -1)
            return 0
        n = store.append_market_tick(df)
        record_spot_prices(dict(zip(df["code"], df["price"], strict=False)))
        self.last_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.last_rows = n
        self.total_rows += n
        self.error = None
        store.save_sync_state("market_tick", {
            "last_ts": self.last_ts, "last_rows": n, "total_rows": self.total_rows})
        return n

    def _capture_post_close_selection_snapshots(self, today: str) -> int:
        """收盘后基于当日/最近交易日已沉淀行情，自动保存四种模式的首次选券快照。"""
        age = store.snapshot_age("bond_comparison")
        # 禁止把多日前的本地旧行情贴上今天的日期；节假日沿用最近交易日的市场日期，
        # 但这里仅在交易日收盘触发。
        if age is None or age > 36 * 3600:
            log.warning("收盘选券快照跳过：比价表沉淀不存在或过旧（age=%s）", age)
            return 0
        from . import macro

        macro_state = macro.macro_snapshot()
        if macro_state.get("error"):
            log.warning("收盘选券快照跳过：宏观状态不可用：%s", macro_state.get("error"))
            return 0
        captured_at = datetime.now().isoformat(timespec="seconds")
        saved = 0
        for profile in ("adaptive", "value", "defensive", "momentum"):
            result = macro.select_bonds(top_n=50, macro=macro_state, profile=profile)
            if result.get("error") or not result.get("rows"):
                log.warning("收盘选券快照未生成：profile=%s error=%s",
                            profile, result.get("error", "empty rows"))
                continue
            if store.save_selection_snapshot(
                snapshot_date=today, profile=profile, capture_phase="post_close",
                captured_at=captured_at, source_as_of=result.get("as_of"),
                macro=result.get("macro") or macro_state,
                weights=result.get("weights") or {}, rows=result.get("rows") or [],
            ):
                saved += 1
        log.info("收盘选券快照完成：%s，新增 %d/4 种模式", today, saved)
        return saved

    def _catchup_close_tick(self) -> None:
        """盘后收盘补采：当日盘中线程没跑（服务晚上才开机）导致收盘 tick 缺失时，
        用最新收盘行情补一条 tick。东财列表接口盘后被拒时，fetch_comparison
        内部走新浪兜底刷新快照；只有快照确实变新鲜了才落库，不用旧数据贴新时间戳。"""
        age_before = store.snapshot_age("bond_comparison")
        if age_before is not None and age_before < 6 * 3600:
            return   # 盘中线程已采过收盘行情，无需补
        df = fetch_comparison(force=True)
        age_after = store.snapshot_age("bond_comparison")
        if age_after is None or age_after > 3600:
            log.warning("盘后补采失败：未能获得新鲜收盘行情（快照 age=%.0fh），不落 tick",
                        (age_after or -1) / 3600)
            return
        n = store.append_market_tick(df)
        record_spot_prices(dict(zip(df["code"], df["price"], strict=False)))
        self.last_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.last_rows = n
        self.total_rows += n
        self.error = None
        store.save_sync_state("market_tick", {
            "last_ts": self.last_ts, "last_rows": n, "total_rows": self.total_rows})
        log.info("盘后收盘补采完成：追加 %d 行（补采前快照 age=%.0fh）",
                 n, (age_before or 0) / 3600)

    def _loop(self):
        pruned_day = None
        selection_captured_day = None
        catchup_day = None
        while not self._stop_event.is_set():
            try:
                if is_trading_time():
                    started = time.time()
                    n = self.sync_once()
                    if n:
                        log.debug("tick 同步 %d 行 %.2fs（累计 %d）",
                                  n, time.time() - started, self.total_rows)
                    if self._stop_event.wait(SYNC_INTERVAL):
                        break
                else:
                    now = datetime.now()
                    today = now.strftime("%Y-%m-%d")
                    if (selection_captured_day != today and is_trading_day(now.date())
                            and now.hour * 100 + now.minute >= 1500):
                        # 每个交易日只尝试一次；无新鲜行情时明确跳过，不用旧行情补造。
                        selection_captured_day = today
                        try:
                            self._capture_post_close_selection_snapshots(today)
                        except Exception:
                            log.exception("收盘选券快照自动保存失败")
                        try:
                            dynamic_result = store.capture_dynamic_backtest_universe_pools(today)
                            log.info("动态回测标的池收盘快照：日期=%s 成功=%d 跳过=%d 错误=%d",
                                     today,
                                     len(dynamic_result["captured"]),
                                     len(dynamic_result["skipped"]), len(dynamic_result["errors"]))
                        except Exception:
                            log.exception("动态回测标的池收盘快照自动保存失败")
                    if catchup_day != today and is_trading_day(now.date()) \
                            and now.hour * 100 + now.minute >= 1500:
                        # 收盘补采每交易日一次：盘中线程没跑时晚上开机也能补到当日收盘
                        catchup_day = today
                        try:
                            self._catchup_close_tick()
                        except Exception:
                            log.exception("盘后收盘补采失败")
                    if pruned_day != today:
                        pruned_day = today
                        deleted = store.prune_market_tick()
                        if deleted:
                            log.info("tick 保留期清理：删除 %d 行（> %d 天）",
                                     deleted, store.TICK_RETAIN_DAYS)
                        # 分钟 K 分周期保留（用户 2026-11-20：1m=5 交易日，
                        # 5/15/30m=30，60m=120，日线全量不清）
                        pruned_bars = store.prune_minute_bars()
                        if any(pruned_bars.values()):
                            log.info("分钟K保留期清理：%s",
                                     {k: v for k, v in pruned_bars.items() if v})
                    if self._stop_event.wait(IDLE_INTERVAL):
                        break
            except Exception as exc:
                self.error = str(exc)[:200]
                log.warning("tick 同步失败，%d 秒后重试：%s", SYNC_INTERVAL, exc)
                if self._stop_event.wait(SYNC_INTERVAL):
                    break


# 进程内唯一实例（与 AlertEngine 同模式：绝不允许第二个同步线程双写）
market_sync = MarketTickSync()


def start_sync() -> bool:
    """入口（server.state.start_background_services 调用）。"""
    return market_sync.start()


def stop_sync(timeout: float = 10.0) -> bool:
    """配套停止入口；可安全重复调用并支持后续重启。"""
    return market_sync.stop(timeout)


def status() -> dict:
    """同步状态（供运维/诊断展示）；线程存活不等于数据持续落库。"""
    thread = market_sync._thread
    return {
        "thread_alive": bool(thread and thread.is_alive()),
        "last_ts": market_sync.last_ts,
        "last_rows": market_sync.last_rows,
        "total_rows": market_sync.total_rows,
        "error": market_sync.error,
        "interval": SYNC_INTERVAL,
        "retain_days": store.TICK_RETAIN_DAYS,
    }
