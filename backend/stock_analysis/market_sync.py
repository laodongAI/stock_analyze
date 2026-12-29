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

SYNC_INTERVAL = 10     # 交易时段同步周期默认值（秒）
IDLE_INTERVAL = 30     # 非交易时段空转周期（秒）
STALE_SKIP_SEC = 20    # 距上次真实网络成功超过该秒数 → 本轮跳过落库

# ---- 需求3（2026-12-01）：行情同步周期用户可配（10/20/30 秒） ----
# 配置持久化在 sync_state 表（复用现有 KV 机制，不新增依赖）；
# 修改后立即唤醒同步线程做一次全量同步（fetch_comparison 本身就是全市场）。
KEY_QUOTE_INTERVAL = "quote_interval"
VALID_QUOTE_INTERVALS = (10, 20, 30)


def get_quote_interval() -> int:
    """读取当前行情同步周期（秒）；未配置或值非法时回退默认 10 秒。"""
    try:
        state = store.load_sync_state(KEY_QUOTE_INTERVAL) or {}
        value = int(state.get("seconds", SYNC_INTERVAL))
    except (TypeError, ValueError):
        return SYNC_INTERVAL
    return value if value in VALID_QUOTE_INTERVALS else SYNC_INTERVAL


def set_quote_interval(seconds: int) -> dict:
    """设置行情同步周期并立即触发一次全量同步（需求3：设置后全量同步）。

    参数:
        seconds: 仅允许 10/20/30。
    返回:
        {ok, interval, msg}。
    """
    seconds = int(seconds)
    if seconds not in VALID_QUOTE_INTERVALS:
        raise ValueError(f"行情同步周期仅支持 {'/'.join(map(str, VALID_QUOTE_INTERVALS))} 秒")
    store.save_sync_state(KEY_QUOTE_INTERVAL, {"seconds": seconds})
    log.info("行情同步周期已设置为 %d 秒，立即触发一次全量同步", seconds)
    market_sync.trigger_now()   # 唤醒线程：下一轮立刻跑（不等旧周期）
    return {"ok": True, "interval": seconds, "msg": f"行情同步周期已设为 {seconds} 秒，已触发全量同步"}


def _record_market_tick_health(started: float, *, success: bool, error=None,
                               received_at: str | None = None) -> None:
    """Record process-local sync attempt evidence without claiming provider or bar identity."""
    try:
        from application.services.market_data_health import market_data_health

        market_data_health.record_attempt(
            "market_tick",
            provider_id="comparison_provider_chain_unresolved",
            success=success,
            started_at=started,
            received_at=received_at,
            fallback_used=None,
            quality_status="unverified",
            error=error,
        )
    except Exception:
        # Health instrumentation must never stop or alter the quote-sync worker.
        log.exception("记录 market_tick 健康状态失败")


class MarketTickSync:
    """全市场 tick 同步器（进程内单例，start() 幂等）。"""

    def __init__(self):
        self._thread = None
        self.last_ts = None        # 最近一次成功落库的时间戳
        self.last_rows = 0         # 最近一轮落库行数
        self.total_rows = 0        # 累计落库行数（含重启前，从 sync_state 恢复）
        self.error = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()   # 提前唤醒信号（改周期/手动触发用）

    def trigger_now(self):
        """唤醒同步线程立即执行一轮全量同步（不等待当前周期结束）。"""
        self._wake_event.set()

    def start(self):
        """启动同步线程（幂等）；首次启动恢复历史累计数。"""
        state = store.load_sync_state("market_tick")
        if state:
            self.total_rows = int(state.get("total_rows", 0))
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop_event = threading.Event()
        # 清理上次 stop() 遗留的唤醒信号：否则重启后会立刻误触发一轮强制同步
        self._wake_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="market-tick-sync")
        self._thread.start()
        log.info("全市场行情同步线程已启动：交易时段每 %d 秒一轮，追加落 market_tick，"
                 "保留最少 %d 天", SYNC_INTERVAL, store.TICK_RETAIN_DAYS)
        return True

    def stop(self, timeout: float = 10.0) -> bool:
        """请求停止并等待线程退出；超时返回False，不伪报停止成功。"""
        self._stop_event.set()
        self._wake_event.set()   # 唤醒等待中的线程让它尽快看到停止标志退出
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
        started = time.monotonic()
        try:
            df = fetch_comparison(force=True)
            age = comparison_last_ok_age()
            if age is None or age > STALE_SKIP_SEC:
                # 降级副本：本轮结果与上轮同源，追加只会制造重复时间戳的旧数据
                _record_market_tick_health(
                    started, success=False, error="SOURCE_RESULT_STALE_OR_UNVERIFIED")
                log.warning("比价表 %.0fs 无真实网络成功，本轮跳过 tick 落库（降级副本不追加）",
                            age or -1)
                return 0
            rows = self._persist_tick(df)
            if rows <= 0:
                _record_market_tick_health(
                    started, success=False, error="MARKET_TICK_PERSIST_RETURNED_ZERO")
                return 0
            _record_market_tick_health(
                started, success=True,
                received_at=datetime.now().astimezone().isoformat(timespec="seconds"))
            return rows
        except Exception as exc:
            _record_market_tick_health(started, success=False, error=exc)
            raise

    def _persist_tick(self, df) -> int:
        n = store.append_market_tick(df)
        if not n:
            return 0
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

    def _catchup_close_tick(self) -> bool:
        """以实际落库为准，只有本轮网络刷新成功才能追加盘后快照。"""
        today = datetime.now().strftime("%Y-%m-%d")
        latest = store.market_tick_health().get("latest_ts") or ""
        if latest.startswith(today + " ") and latest >= today + " 15:00:00":
            return True
        started = time.monotonic()
        df = fetch_comparison(force=True)
        age = comparison_last_ok_age()
        if (age is None or not 0 <= age <= min(STALE_SKIP_SEC, time.monotonic() - started)
                or datetime.now().strftime("%Y-%m-%d") != today):
            log.warning("盘后补采未获得本轮新鲜行情，不落 tick")
            return False
        n = self._persist_tick(df)
        if n:
            log.info("盘后收盘补采完成：追加 %d 行", n)
        return bool(n)

    def _loop(self):
        pruned_day = None
        selection_captured_day = None
        catchup_day = None
        retry_at = 0.0
        while not self._stop_event.is_set():
            try:
                # forced：改周期/手动触发要求立即做一次全量同步（盘后同样执行，
                # fetch_comparison 内部有新浪兜底，收盘后拿到的是当日收盘行情）
                forced = self._wake_event.is_set()
                if is_trading_time() or forced:
                    self._wake_event.clear()
                    started = time.time()
                    n = self.sync_once()
                    if n:
                        log.debug("tick 同步 %d 行 %.2fs（累计 %d%s）",
                                  n, time.time() - started, self.total_rows,
                                  "，强制触发" if forced and not is_trading_time() else "")
                    if not is_trading_time():
                        continue   # 盘后强制同步完成，回到空转分支
                    # 需求3：周期每轮现读（改设置即时生效）；stop() 同时置位 wake，
                    # 因此等 wake 即可覆盖「到点/提前唤醒/停止」三种情况。
                    self._wake_event.wait(timeout=get_quote_interval())
                    if self._stop_event.is_set():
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
                    if (catchup_day != today and is_trading_day(now.date())
                            and now.hour * 100 + now.minute >= 1500
                            and time.monotonic() >= retry_at):
                        retry_at = time.monotonic() + 900
                        try:
                            if self._catchup_close_tick():
                                catchup_day = today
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
                        # 每日数据维护（2026-12-14 数据审计缺口修复）：
                        # 全市场正股日线增量沉淀 → daily_bar(asset='stock')。
                        # 转债事件采集不在这里——cb_events 自带 6 小时线程
                        # （server/state.py 启动），频率更高且可独立观测。
                        if is_trading_day(now.date()):
                            try:
                                from . import data as _data
                                _data.sync_stock_dailies()
                            except Exception as exc:
                                log.warning("正股日线每日批量同步失败：%s", exc)
                            # 转债 15/30 分钟全市场沉淀（补齐 V2 节点声明周期）
                            try:
                                from . import bonds as _bonds
                                _bonds.sync_bond_minute_periods()
                            except Exception as exc:
                                log.warning("转债15/30分钟每日批量沉淀失败：%s", exc)
                    # 空转也等 wake：盘后改设置能立即被唤醒做强制同步
                    self._wake_event.wait(IDLE_INTERVAL)
                    if self._stop_event.is_set():
                        break
            except Exception as exc:
                self.error = str(exc)[:200]
                retry = get_quote_interval()
                log.warning("tick 同步失败，%d 秒后重试：%s", retry, exc)
                self._wake_event.wait(retry)
                if self._stop_event.is_set():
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
    """同步状态（供运维/诊断展示）；同时核对数据库实际最新落库时间。"""
    thread = market_sync._thread
    persisted_latest = None
    try:
        persisted_latest = store.market_tick_health().get("latest_ts")
    except Exception as exc:
        log.warning("读取 market_tick 实际健康状态失败：%s", exc)
    return {
        "thread_alive": bool(thread and thread.is_alive()),
        "last_ts": persisted_latest or market_sync.last_ts,
        "last_rows": market_sync.last_rows,
        "total_rows": market_sync.total_rows,
        "error": market_sync.error,
        "interval": get_quote_interval(),
        "valid_intervals": list(VALID_QUOTE_INTERVALS),
        "retain_days": store.TICK_RETAIN_DAYS,
    }
