"""akshare（东方财富接口）数据抓取 + 本地 CSV 缓存。"""
import os
import time

import akshare as ak
import pandas as pd

from domains.market import bar_aggregation as _bar_aggregation
from domains.market import bar_schedule as _bar_schedule
from application.services.market_data_sync import MarketDataSyncService
from application.services.stock_market_data import StockMarketDataService
from application.services.daily_market_data import DailyMarketDataService
from application.services.stock_kline_history import StockKlineHistoryService
from application.services.stock_daily_sync import StockDailySyncService
from infrastructure.persistence.repositories.v1_minute_bar_port_adapter import V1MinuteBarRepositoryAdapter
from infrastructure.persistence.repositories.v1_daily_bar_port_adapter import V1DailyBarRepositoryAdapter
from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import V1StockBarRepositoryAdapter
from infrastructure.market_data.providers.akshare_compat import (
    _CodeIdMap,
    patch_code_id_map as _patch_akshare_code_id_map,
)
from .log import get_logger
from infrastructure.market_data.source_guard import (EASTMONEY, EAST_HIS, EAST_LIST, SINA, NORMAL,
                           SourceBusyError, SourceUnavailableError, after_request,
                           before_request, block_source, on_recover)
from infrastructure.market_data.providers.registry import get_market_data_provider
from infrastructure.market_data.normalization import normalize_ohlc as _normalize_ohlc
from infrastructure.market_data.providers import eastmoney as _eastmoney
from infrastructure.market_data.providers.akshare_daily import AkShareDailyProvider
from infrastructure.market_data.cache.csv_daily_history import CsvDailyHistoryCache
from infrastructure.market_data.retry import call_bounded as _infra_call_bounded, MarketDataRetryExecutor

# Legacy names remain aliases to the canonical EastMoney adapter.
EM_HIS_HOSTS = _eastmoney.EM_HIS_HOSTS
EM_LIST_HOSTS = _eastmoney.EM_LIST_HOSTS
UT_KLINE = _eastmoney.UT_KLINE
UT_LIST = _eastmoney.UT_LIST
UT_TRENDS = _eastmoney.UT_TRENDS
EastmoneyResponseError = _eastmoney.EastmoneyResponseError
_retry_after_seconds = _eastmoney._retry_after_seconds

_eastmoney_provider = get_market_data_provider("eastmoney")
_sina = get_market_data_provider("sina")
_tencent = get_market_data_provider("tencent")

log = get_logger("data")

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache")

# 单次数据源调用的硬超时（秒）：akshare 内部 requests 多数不带 timeout，
# TCP 半死会长期挂住调用线程；超时后调用方立即失败，卡死的子线程为 daemon 随进程消亡
FETCH_TIMEOUT = 30.0



def _patch_code_id_map():
    """Compatibility entry point to the Infrastructure-owned AkShare patch."""
    _patch_akshare_code_id_map(log)


# 补丁是否已应用（幂等标记）：审计 C14 要求 import 期不得有副作用，
# 因此改为在首次真正调用数据源前由 ensure_akshare_patch() 现场应用
_PATCH_APPLIED = False


def ensure_akshare_patch():
    """确保 akshare 的代码表补丁已生效（幂等，仅首次真正打补丁）。

    审计 C14：原先在模块导入时就调用，导致 import data 会去加载 akshare 子模块；
    改为在数据源调用前调用，既保留兜底能力，又让 import 保持纯粹。
    """
    global _PATCH_APPLIED
    if _PATCH_APPLIED:
        return
    _PATCH_APPLIED = True
    _patch_code_id_map()




def normalize_ohlc(df: pd.DataFrame, time_col: str) -> pd.DataFrame:
    """Compatibility entry point to the shared market-data normalizer."""
    return _normalize_ohlc(df, time_col)


# EastMoney wire protocol and Provider implementation are owned by Infrastructure.

_EM_HEADERS = _eastmoney._EM_HEADERS


def _eastmoney_source_for_hosts(hosts) -> str:
    return _eastmoney._source_for_hosts(hosts)


def em_get_json(path: str, params: dict, hosts=EM_HIS_HOSTS, timeout: float = 15.0,
                priority: str = NORMAL, source: str | None = None) -> dict:
    # Pass legacy monkeypatch seams into the canonical provider during migration.
    return _eastmoney.em_get_json(
        path, params, hosts, timeout, priority, source,
        before_request_fn=before_request,
        after_request_fn=after_request,
        block_source_fn=block_source,
    )


def em_kline(secid: str, klt: str, fq: str = "1", beg: str = "0",
             end: str = "20500000", priority: str = NORMAL) -> pd.DataFrame:
    # Inject the compatibility function so legacy monkeypatches and test doubles remain effective.
    return _eastmoney.em_kline(secid, klt, fq, beg, end, priority, get_json=em_get_json)


def em_trends(secid: str, ndays: int = 5, priority: str = NORMAL) -> pd.DataFrame:
    return _eastmoney.em_trends(secid, ndays, priority, get_json=em_get_json)


def stock_secid(symbol: str) -> str:
    return _eastmoney._secid(symbol)


def _call_bounded(fn, timeout: float = FETCH_TIMEOUT):
    """兼容入口：带硬超时的同步 provider 调用。"""
    return _infra_call_bounded(fn, timeout)


def retry_call(fn, tries=3, wait=2, source: str | None = None,
               priority: str = NORMAL):
    """兼容入口：通过 Infrastructure retry executor 统一执行外部请求。"""
    executor = MarketDataRetryExecutor(
        ensure_patch=ensure_akshare_patch,
        before_request=before_request,
        after_request=after_request,
        source_unavailable_type=SourceUnavailableError,
        scheduled_sources=(EAST_HIS, EAST_LIST),
        bounded_call=_call_bounded,
        sleep=time.sleep,
        logger=log,
    )
    return executor.call(fn, tries, wait, source, priority)


# ---------------- 分钟线增量补缺（交易时段bar网格） ----------------


def _now() -> pd.Timestamp:
    """当前时刻（集中一处，便于测试注入固定时间）。"""
    return pd.Timestamp.now()


def bar_grid(day, period_min: int) -> list[pd.Timestamp]:
    return _bar_schedule.bar_grid(day, period_min)


def bars_per_day(period_min: int) -> int:
    return _bar_schedule.bars_per_day(period_min)


def expected_last_bar(period_min: int, now=None) -> pd.Timestamp:
    from . import store
    return _bar_schedule.expected_last_bar(period_min, now, store.last_trading_day)


def count_missing_bars(last_dt, period_min: int, now=None, cap: int | None = None) -> int:
    from . import store
    return _bar_schedule.count_missing_bars(
        last_dt, period_min, now, store.is_trading_day, cap
    )


def initial_beg_date(period_min: int, initial_bars: int, now=None) -> str:
    from . import store
    return _bar_schedule.initial_beg_date(
        period_min, initial_bars, now, store.is_trading_day
    )


# 分钟线缺口冷却状态由旧入口保留；用例编排已迁入 Application。
_gap_cooldown: dict[tuple[str, str, str], float] = {}
GAP_COOLDOWN_SEC = 300.0
BUSY_RETRY_SEC = 5.0
on_recover(lambda: _gap_cooldown.clear())


_market_sync_service: MarketDataSyncService | None = None


def _get_market_sync_service() -> MarketDataSyncService:
    global _market_sync_service
    if _market_sync_service is None:
        from . import store
        from .config import FETCH_PARAMS

        minute_repository = V1MinuteBarRepositoryAdapter(
            market_bars=store._get_market_bar_repository(),
            ttl=store.ttl,
            is_trading_time=store.is_trading_time,
            is_trading_day=store.is_trading_day,
            last_trading_day=store.last_trading_day,
        )
        _market_sync_service = MarketDataSyncService(
            repository=minute_repository,
            fetch_params=FETCH_PARAMS,
            normalizer=normalize_ohlc,
            source_unavailable_types=(SourceUnavailableError,),
            source_busy_types=(SourceBusyError,),
            logger=log,
            now=_now,
            monotonic=time.monotonic,
            gap_cooldown=_gap_cooldown,
            gap_cooldown_seconds=GAP_COOLDOWN_SEC,
            busy_retry_seconds=BUSY_RETRY_SEC,
        )
    return _market_sync_service


def accumulate_minute(asset: str, code: str, period: str, fetch_window,
                      ttl_seconds: float | None = None,
                      volume_metadata: dict | None = None,
                      page_limit: int | None = None):
    """兼容入口：委托 Application MarketDataSyncService 执行累计取数。"""
    return _get_market_sync_service().accumulate_minute(
        asset, code, period, fetch_window, ttl_seconds, volume_metadata, page_limit
    )


_daily_market_data_service: DailyMarketDataService | None = None


_akshare_daily_provider = AkShareDailyProvider(ak)


def _akshare_daily(symbol: str, start: str, end: str) -> pd.DataFrame:
    return _akshare_daily_provider.fetch_daily(symbol, start, end)


def _akshare_sina_daily(symbol: str) -> pd.DataFrame:
    return _akshare_daily_provider.fetch_sina_daily(symbol)


def _akshare_sina_stock_daily(symbol: str) -> pd.DataFrame:
    return _akshare_daily_provider.fetch_sina_stock_daily(
        symbol, _sina.stock_symbol,
    )


def _akshare_index_daily() -> pd.DataFrame:
    return _akshare_daily_provider.fetch_index_daily()


def _eastmoney_stock_daily(symbol: str) -> pd.DataFrame:
    return em_kline(stock_secid(symbol), "101")


def _tencent_stock_daily(symbol: str) -> pd.DataFrame:
    frame = _tencent.kline(_tencent.stock_symbol(symbol), 240, _tencent.MAX_BARS)
    frame = frame.rename(columns={"datetime": "date"})
    frame["date"] = frame["date"].dt.normalize()
    return frame[["date", "open", "high", "low", "close", "volume"]]


def _get_daily_market_data_service() -> DailyMarketDataService:
    global _daily_market_data_service
    if _daily_market_data_service is None:
        _daily_market_data_service = DailyMarketDataService(
            cache=CsvDailyHistoryCache(CACHE_DIR),
            eastmoney_daily=_akshare_daily,
            sina_daily=_akshare_sina_daily,
            index_daily=_akshare_index_daily,
            eastmoney_stock_daily=_eastmoney_stock_daily,
            sina_stock_daily=_akshare_sina_stock_daily,
            tencent_stock_daily=_tencent_stock_daily,
            retry_call=lambda fn, **kwargs: retry_call(fn, **kwargs),
            normalizer=lambda frame, column: normalize_ohlc(frame, column),
            eastmoney_source=EASTMONEY,
            sina_source=SINA,
            logger=log,
        )
    return _daily_market_data_service


def fetch_daily(symbol: str, start: str, end: str, use_cache=True) -> pd.DataFrame:
    return _get_daily_market_data_service().fetch_daily(symbol, start, end, use_cache)


_stock_market_data_service: StockMarketDataService | None = None


def _get_stock_market_data_service() -> StockMarketDataService:
    """Return the process-scoped Application service for stock minute data."""
    global _stock_market_data_service
    if _stock_market_data_service is None:
        _stock_market_data_service = StockMarketDataService(
            providers={
                "eastmoney": _eastmoney_provider,
                "sina": _sina,
                "tencent": _tencent,
            },
            accumulate_minute=accumulate_minute,
            logger=log,
        )
    return _stock_market_data_service


def fetch_minute(symbol: str, period: str = "15",
                 page_limit: int | None = None) -> pd.DataFrame:
    """正股分钟线兼容入口：复用 Application 服务并执行东财/新浪/腾讯降级链。"""
    return _get_stock_market_data_service().fetch_minute(
        symbol, period, page_limit,
    )


def _stock_daily_sina(symbol: str) -> pd.DataFrame:
    """兼容入口：正股全量日线的新浪兜底，成交量统一换算为手。"""
    return _get_daily_market_data_service().stock_daily_sina(symbol)


def _stock_daily(symbol: str) -> pd.DataFrame:
    """兼容入口：正股全量日线东财→新浪→腾讯三级降级。"""
    return _get_daily_market_data_service().stock_daily(symbol)


def fetch_index_daily(start: str, end: str, use_cache=True) -> pd.DataFrame:
    return _get_daily_market_data_service().fetch_index_daily(start, end, use_cache)


_stock_kline_history_service: StockKlineHistoryService | None = None


def _get_stock_kline_history_service() -> StockKlineHistoryService:
    global _stock_kline_history_service
    if _stock_kline_history_service is None:
        from . import store
        stock_bar_repository = V1StockBarRepositoryAdapter(
            market_bars=store._get_market_bar_repository(),
        )
        _stock_kline_history_service = StockKlineHistoryService(
            repository=stock_bar_repository,
            resample_minute=resample_minute_from5,
            resample_weekly=resample_weekly,
        )
    return _stock_kline_history_service


def fetch_stock_kline_page(symbol: str, period: str, before: pd.Timestamp | None = None,
                            limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """兼容入口：从本地沉淀按时间游标读取正股K线历史页。"""
    return _get_stock_kline_history_service().fetch_page(
        symbol, period, before, limit,
    )


_stock_daily_sync_service: StockDailySyncService | None = None


def _fetch_stock_daily_eastmoney(symbol: str, beg: str, end: str) -> pd.DataFrame:
    return em_kline(stock_secid(symbol), "101", fq="1", beg=beg, end=end)


def _get_stock_daily_sync_service() -> StockDailySyncService:
    global _stock_daily_sync_service
    if _stock_daily_sync_service is None:
        from . import store
        daily_repository = V1DailyBarRepositoryAdapter(
            market_bars=store._get_market_bar_repository(),
            universe=store._get_universe_repository(),
            last_trading_day=store.last_trading_day,
        )
        _stock_daily_sync_service = StockDailySyncService(
            repository=daily_repository,
            fetch_eastmoney=_fetch_stock_daily_eastmoney,
            fetch_fallback=_stock_daily,
            normalizer=normalize_ohlc,
            logger=log,
        )
    return _stock_daily_sync_service


def _stock_daily_page(symbol: str, limit: int,
                      before: pd.Timestamp | None = None):
    """兼容入口：有限同步正股日线，并从 SQLite 读取最近页。"""
    return _get_stock_daily_sync_service().fetch_page(symbol, limit, before)


def sync_stock_dailies(limit: int | None = None,
                       sleep_sec: float = 0.2) -> dict:
    """兼容入口：批量同步转债清单对应的正股日线。"""
    return _get_stock_daily_sync_service().sync_all(limit, sleep_sec)


def fetch_stock_kline_initial_page(symbol: str, period: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """正股K线首屏：同步有限窗口后统一走本地游标分页服务。"""
    limit = max(100, min(int(limit), 1000))
    if period in ("1", "5"):
        fetch_minute(symbol, period, page_limit=limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        fetch_minute(
            symbol, "5",
            page_limit=min(20000, (limit + 3) * factor),
        )
    elif period in ("daily", "weekly"):
        _stock_daily_page(symbol, 1)
    else:
        raise ValueError(f"不支持的正股K线周期：{period}")
    return fetch_stock_kline_page(symbol, period, limit=limit)


def fetch_stock_kline_tail(symbol: str, period: str, warmup_bars: int = 120) -> pd.DataFrame:
    """正股最新行情增量入口，只同步和读取有限预热窗口。"""
    return fetch_stock_kline_initial_page(symbol, period, max(100, warmup_bars))[0]


def fetch_stock_kline(symbol: str, period: str) -> pd.DataFrame:
    """正股K线统一入口（累计架构）：
    1/5分钟直抓沉淀；15/30/60 由累计5分钟重采样；daily 东财全量日线；
    weekly 由日线聚合（口径与本地沉淀一致）。"""
    if period in ("15", "30", "60"):
        return resample_minute_from5(fetch_minute(symbol, "5"), int(period))
    if period in ("daily", "weekly"):
        from .store import ttl as _ttl
        daily = _ttl(f"stock_kl_{symbol}_daily", 60, lambda: _stock_daily(symbol))
        if period == "daily":
            return daily
        return _ttl(f"stock_kl_{symbol}_weekly", 60, lambda: resample_weekly(daily))
    return fetch_minute(symbol, period)




def resample_minute_from5(df: pd.DataFrame, to_min: int) -> pd.DataFrame:
    """兼容入口：委托 Market Domain 聚合5分钟K线。"""
    return _bar_aggregation.resample_minute_from5(df, to_min)


def resample_weekly(df: pd.DataFrame) -> pd.DataFrame:
    """兼容入口：委托 Market Domain 聚合周线。"""
    return _bar_aggregation.resample_weekly(df)
