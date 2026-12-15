"""本地沉淀层（SQLite）：转债清单/正股映射/板块归属/日线与分钟线历史。

原则：
  - 清单、映射、板块、日线：每日最多抓一次，其余时间直接读本地；
  - 分钟线：交易时段实时抓取并逐日沉淀（数据源只给约4~5天，靠本地累积深度）；
  - 非交易时段分钟线也直接读本地，不再重复抓历史。
"""
import os
import sqlite3
import threading
import time
from datetime import date, datetime

import pandas as pd

from infrastructure.cache import local_ttl as _local_ttl
from infrastructure.cache.path_scoped import is_path_scoped_cache_fresh
from infrastructure.persistence.sqlite import SQLiteUnitOfWork
from infrastructure.persistence.row_mapping import row_to_dict as _row_to_dict
from infrastructure.persistence.sqlite import v1_database as _v1_database
from .log import get_logger
from .performance import timed

from infrastructure.persistence.v1_repository_factory import V1RepositoryFactory
from infrastructure.persistence.repositories.v1_universe import SQLiteV1UniverseRepository
from infrastructure.persistence.repositories.v1_bond_profiles import (
    SQLiteV1BondProfileRepository,
)

from infrastructure.persistence.repositories.v1_market_bars import (
    MINUTE_RETAIN_DAYS,
    SQLiteV1MarketBarRepository,
)

from infrastructure.persistence.repositories.v1_snapshots import (
    SQLiteV1SnapshotRepository,
)

from infrastructure.persistence.repositories.v1_market_ticks import (
    SQLiteV1MarketTickRepository,
)

from infrastructure.persistence.repositories.v1_fusion_strategies import (
    SQLiteV1FusionStrategyRepository,
)

from infrastructure.persistence.repositories.v1_sync_state import (
    SQLiteV1SyncStateRepository,
)
from application.services.trading_calendar_loader import TradingCalendarLoader
from application.services.universe_sync import UniverseSyncService
from application.services.v1_store_service_registry import V1StoreServiceRegistry
from application.services.dynamic_backtest_pools import (
    DYNAMIC_POOL_FIELDS as _DYNAMIC_POOL_FIELDS,
    DYNAMIC_POOL_FILTER_KEYS as _DYNAMIC_POOL_FILTER_KEYS,
    DynamicBacktestPoolService,
    validate_dynamic_pool_filters,
)
from infrastructure.persistence.repositories.v1_dynamic_backtest_pools import (
    SQLiteV1DynamicBacktestPoolRepository,
)

from infrastructure.persistence.repositories.v1_backtest_pools import (
    SQLiteV1BacktestPoolRepository,
)

from infrastructure.persistence.repositories.v1_bond_queries import (
    SQLiteV1BondQueryRepository,
)
from infrastructure.persistence.repositories.v1_store_status import (
    SQLiteV1StoreStatusRepository,
)
from domains.market import trading_calendar as _trading_calendar
from domains.market.volume_provenance import validate_minute_volume_metadata as _validate_volume_metadata
from infrastructure.market_data.providers.akshare_calendar import AkShareTradingCalendarProvider
from infrastructure.market_data.cache.json_industry_mapping import JsonIndustryMappingRepository

# Preserve legacy module attributes while the implementations live in Infrastructure.
_cache = _local_ttl._cache
GATE_TIMEOUT = _local_ttl.GATE_TIMEOUT
_inflight = _local_ttl._inflight
_ttl_cache = _local_ttl._ttl_cache
_ttl_lock = _local_ttl._ttl_lock
ttl = _local_ttl.ttl
ttl_age = _local_ttl.ttl_age
ttl_get = _local_ttl.ttl_get
ttl_put = _local_ttl.ttl_put

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache")
DB_PATH = os.path.join(CACHE_DIR, "store.db")
_local = _v1_database._local
_schema_migration_lock = _v1_database._schema_migration_lock
_status_cache = None
_status_cache_path: str | None = None
# 模块日志器
log = get_logger("store")



def _conn() -> sqlite3.Connection:
    """Compatibility entry point to the Infrastructure-owned V1 store connection."""
    return _v1_database.get_connection(DB_PATH)


def connect() -> sqlite3.Connection:
    """本线程的沉淀库连接（WAL，建表幂等）。跨模块统一入口。"""
    return _conn()


def row_to_dict(columns, row):
    """兼容入口：委托 Infrastructure 统一完成 SQLite 行映射和列数校验。"""
    return _row_to_dict(columns, row)


def checkpoint():
    """兼容入口：截断 V1 WAL 文件。"""
    return _v1_database.checkpoint(DB_PATH, logger=log)


# ---------------- 交易日历（审计 B7） ----------------
# Keep legacy state names for tests and integrations that inject calendar fixtures.
_calendar_loaded = False
_calendar_holidays: set[str] = set()
_calendar_lock = threading.Lock()
_calendar_provider = AkShareTradingCalendarProvider()


def _exchange_local_datetime(now: datetime | None = None) -> datetime:
    return _trading_calendar.exchange_local_datetime(now)


def refresh_trading_calendar() -> bool:
    """兼容入口：委托 Application loader 加载交易日历，失败时仍按周末降级。

    Loader 在调用时读取 Provider 和日期构造器，保留旧测试/集成的 monkeypatch seam。
    """
    def set_loaded(holidays: set[str]) -> None:
        global _calendar_loaded, _calendar_holidays
        _calendar_holidays = holidays
        _calendar_loaded = True

    loader = TradingCalendarLoader(
        provider=_calendar_provider,
        build_holiday_dates=_trading_calendar.build_holiday_dates,
        logger=log,
    )
    return loader.refresh(
        is_loaded=lambda: _calendar_loaded,
        lock=_calendar_lock,
        set_loaded=set_loaded,
    )


def is_trading_day(d: date) -> bool:
    return _trading_calendar.is_trading_day(
        d, _calendar_loaded, _calendar_holidays,
    )


def is_trading_time(now: datetime | None = None) -> bool:
    return _trading_calendar.is_trading_time(
        now, _calendar_loaded, _calendar_holidays,
    )


def in_opening_window(now: datetime | None = None) -> bool:
    return _trading_calendar.in_opening_window(now)


def last_trading_day(now: datetime | None = None) -> date:
    return _trading_calendar.last_trading_day(
        now, _calendar_loaded, _calendar_holidays,
    )


def is_calendar_loaded() -> bool:
    return _calendar_loaded


_repository_factory = V1RepositoryFactory(
    connection_factory=lambda: _conn(),
    database_path=lambda: DB_PATH,
    logger=log,
    is_trading_day=lambda day: is_trading_day(day),
    is_calendar_loaded=lambda: is_calendar_loaded(),
    last_trading_day=lambda now=None: last_trading_day(now),
    row_to_dict=lambda columns, row: row_to_dict(columns, row),
)

_service_registry = V1StoreServiceRegistry(
    repository_factory=_repository_factory,
    database_path=lambda: DB_PATH,
    logger=log,
    unit_of_work_factory=lambda: SQLiteUnitOfWork(
        DB_PATH, timeout=30, busy_timeout_ms=30000, foreign_keys=False,
    ),
)


_universe_repository: SQLiteV1UniverseRepository | None = None


def _get_universe_repository() -> SQLiteV1UniverseRepository:
    global _universe_repository
    if _universe_repository is None:
        _universe_repository = _repository_factory.universe()
    return _universe_repository


def fetched_today(key: str) -> bool:
    return _get_universe_repository().fetched_today(key)


def mark_fetched(key: str):
    return _get_universe_repository().mark_fetched(key)


_universe_sync_service: UniverseSyncService | None = None


def _get_universe_sync_service() -> UniverseSyncService:
    global _universe_sync_service
    if _universe_sync_service is None:
        _universe_sync_service = _service_registry.universe_sync(
            universe_repository=_get_universe_repository(),
            mapping_repository=JsonIndustryMappingRepository(CACHE_DIR),
        )
    return _universe_sync_service


def save_universe(comp: pd.DataFrame):
    """兼容入口：保存每日可转债清单及正股映射。"""
    return _get_universe_sync_service().save(comp)


def load_universe() -> pd.DataFrame:
    return _get_universe_repository().load_universe()


_bond_profile_repository: SQLiteV1BondProfileRepository | None = None


def _get_bond_profile_repository() -> SQLiteV1BondProfileRepository:
    global _bond_profile_repository
    if _bond_profile_repository is None:
        _bond_profile_repository = _repository_factory.bond_profiles()
    return _bond_profile_repository


def upsert_bond_profiles(rows: list[dict]) -> None:
    return _get_bond_profile_repository().upsert_bond_profiles(rows)


def get_bond_profile_history(code: str, limit: int = 100) -> list[dict]:
    return _get_bond_profile_repository().get_bond_profile_history(code, limit)


def get_bond_profile_as_of(code: str, as_of_date: str) -> dict | None:
    return _get_bond_profile_repository().get_bond_profile_as_of(code, as_of_date)


def upsert_bond_profile_events(rows: list[dict], source: str) -> int:
    return _get_bond_profile_repository().upsert_bond_profile_events(rows, source)


def get_bond_profile_events_as_of(code: str, as_of_date: str) -> list[dict]:
    return _get_bond_profile_repository().get_bond_profile_events_as_of(code, as_of_date)


def update_profile_industry(stock_code: str, industry: str) -> None:
    return _get_bond_profile_repository().update_profile_industry(stock_code, industry)


def upsert_industry_bulk(stock_industry: dict[str, str]) -> None:
    return _get_bond_profile_repository().upsert_industry_bulk(stock_industry)


def load_profile_industry_map() -> dict[str, str]:
    return _get_bond_profile_repository().load_profile_industry_map()


def profile_stats() -> dict:
    return _get_bond_profile_repository().profile_stats()


def set_industry(stock_code: str, industry: str):
    return _get_universe_repository().set_industry(stock_code, industry)


_market_bar_repository: SQLiteV1MarketBarRepository | None = None


def _get_market_bar_repository() -> SQLiteV1MarketBarRepository:
    global _market_bar_repository
    if _market_bar_repository is None:
        _market_bar_repository = _repository_factory.market_bars()
    return _market_bar_repository


@timed("db.merge_daily")
def merge_daily(asset: str, code: str, df: pd.DataFrame):
    return _get_market_bar_repository().merge_daily(asset, code, df)


@timed("db.load_daily")
def load_daily(asset: str, code: str) -> pd.DataFrame:
    return _get_market_bar_repository().load_daily(asset, code)


@timed("db.load_minute_page")
def load_minute_page(asset: str, code: str, period: str, before: str | None = None,
                     limit: int = 501, inclusive: bool = False) -> pd.DataFrame:
    return _get_market_bar_repository().load_minute_page(
        asset, code, period, before, limit, inclusive
    )


@timed("db.load_daily_page")
def load_daily_page(asset: str, code: str, before: str | None = None,
                    limit: int = 501, inclusive: bool = False) -> pd.DataFrame:
    return _get_market_bar_repository().load_daily_page(
        asset, code, before, limit, inclusive
    )


def validate_minute_volume_metadata(metadata, expected_period: str | None = None) -> dict:
    """兼容入口：校验分钟成交量来源、单位、模式和周期。"""
    return _validate_volume_metadata(metadata, expected_period)


@timed("db.merge_minute")
def merge_minute(asset: str, code: str, period: str, df: pd.DataFrame,
                 volume_metadata: dict | None = None):
    return _get_market_bar_repository().merge_minute(
        asset, code, period, df, volume_metadata
    )


@timed("db.load_minute")
def load_minute(asset: str, code: str, period: str) -> pd.DataFrame:
    return _get_market_bar_repository().load_minute(asset, code, period)


_snapshot_repository: SQLiteV1SnapshotRepository | None = None


def _get_snapshot_repository() -> SQLiteV1SnapshotRepository:
    global _snapshot_repository
    if _snapshot_repository is None:
        _snapshot_repository = _repository_factory.snapshots()
    return _snapshot_repository


def save_snapshot(name: str, df: pd.DataFrame):
    return _get_snapshot_repository().save_snapshot(name, df)


def load_snapshot(name: str) -> tuple[pd.DataFrame, str | None]:
    return _get_snapshot_repository().load_snapshot(name)


def snapshot_age(name: str) -> float | None:
    return _get_snapshot_repository().snapshot_age(name)


def save_selection_snapshot(snapshot_date: str, profile: str, capture_phase: str,
                            captured_at: str, source_as_of: str | None,
                            macro: dict, weights: dict, rows: list) -> bool:
    return _get_snapshot_repository().save_selection_snapshot(
        snapshot_date, profile, capture_phase, captured_at, source_as_of,
        macro, weights, rows,
    )


def list_selection_snapshots(start_date: str | None = None,
                             end_date: str | None = None,
                             profile: str | None = None,
                             limit: int = 100) -> list[dict]:
    return _get_snapshot_repository().list_selection_snapshots(
        start_date, end_date, profile, limit,
    )


def status() -> dict:
    global _status_cache, _status_cache_path
    now = time.time()
    if is_path_scoped_cache_fresh(
        _status_cache, _status_cache_path, DB_PATH, now=now, ttl_seconds=30,
    ):
        return _status_cache[1]
    out = _get_store_status_repository().status()
    _status_cache = (now, out)
    _status_cache_path = DB_PATH
    return out


# ---------------- 全市场行情 tick（10 秒同步追加，用户 2026-11-17） ----------------
# 保留期下限：更早的数据允许清理（保证「最少保留 100 天」），调大可永久保留
TICK_RETAIN_DAYS = 100


_store_status_repository: SQLiteV1StoreStatusRepository | None = None
_store_status_repository_path: str | None = None


def _get_store_status_repository() -> SQLiteV1StoreStatusRepository:
    global _store_status_repository, _store_status_repository_path
    if _store_status_repository is None or _store_status_repository_path != DB_PATH:
        _store_status_repository = _repository_factory.store_status(DB_PATH, TICK_RETAIN_DAYS)
        _store_status_repository_path = DB_PATH
    return _store_status_repository


_market_tick_repository: SQLiteV1MarketTickRepository | None = None


def _get_market_tick_repository() -> SQLiteV1MarketTickRepository:
    global _market_tick_repository
    if _market_tick_repository is None:
        _market_tick_repository = _repository_factory.market_ticks()
    return _market_tick_repository


@timed("db.append_market_tick")
def append_market_tick(comp: pd.DataFrame) -> int:
    return _get_market_tick_repository().append_market_tick(comp)


@timed("db.load_market_ticks")
def load_market_ticks(code: str, start: str = "", end: str = "",
                      limit: int = 10000) -> pd.DataFrame:
    return _get_market_tick_repository().load_market_ticks(code, start, end, limit)


# 分钟 K 分周期保留窗口（交易日，用户 2026-11-20 定）：
# 1 分钟找炒作风格 5 天足够；5/15/30 分钟操作与回测 30 天；60 分钟看趋势 120 天；
# 日线全量（daily_bar 不参与清理）。
def prune_minute_bars() -> dict:
    return _get_market_bar_repository().prune_minute_bars()


def prune_market_tick(keep_days: int = TICK_RETAIN_DAYS) -> int:
    return _get_market_tick_repository().prune_market_tick(keep_days)


_fusion_strategy_repository: SQLiteV1FusionStrategyRepository | None = None


def _get_fusion_strategy_repository() -> SQLiteV1FusionStrategyRepository:
    global _fusion_strategy_repository
    if _fusion_strategy_repository is None:
        _fusion_strategy_repository = _repository_factory.fusion_strategies()
    return _fusion_strategy_repository


def save_fusion_strategy(strategy_id: str, name: str, description: str,
                         config: dict, execution: dict) -> dict:
    return _get_fusion_strategy_repository().save_fusion_strategy(
        strategy_id, name, description, config, execution,
    )


def list_fusion_strategies(limit: int = 100) -> list[dict]:
    return _get_fusion_strategy_repository().list_fusion_strategies(limit)


def list_fusion_strategy_versions(limit: int = 500) -> list[dict]:
    return _get_fusion_strategy_repository().list_fusion_strategy_versions(limit)


def get_fusion_strategy(strategy_id: str, version: int | None = None) -> dict | None:
    return _get_fusion_strategy_repository().get_fusion_strategy(strategy_id, version)


_sync_state_repository: SQLiteV1SyncStateRepository | None = None


def _get_sync_state_repository() -> SQLiteV1SyncStateRepository:
    global _sync_state_repository
    if _sync_state_repository is None:
        _sync_state_repository = _repository_factory.sync_state()
    return _sync_state_repository


def save_sync_state(name: str, state: dict):
    return _get_sync_state_repository().save_sync_state(name, state)


def load_sync_state(name: str) -> dict | None:
    return _get_sync_state_repository().load_sync_state(name)


@timed("db.market_tick_health")
def market_tick_health() -> dict:
    return _get_market_tick_repository().market_tick_health()


def tick_status() -> dict:
    """兼容入口：读取 tick 同步状态。"""
    return _get_store_status_repository().tick_status()



_dynamic_backtest_pool_service: DynamicBacktestPoolService | None = None
_dynamic_backtest_pool_service_path: str | None = None


def _get_dynamic_backtest_pool_service() -> DynamicBacktestPoolService:
    global _dynamic_backtest_pool_service, _dynamic_backtest_pool_service_path
    current_path = os.path.abspath(DB_PATH)
    if (
        _dynamic_backtest_pool_service is None
        or _dynamic_backtest_pool_service_path != current_path
    ):
        _dynamic_backtest_pool_service = _service_registry.dynamic_backtest_pools()
        _dynamic_backtest_pool_service_path = current_path
    return _dynamic_backtest_pool_service


def _validate_dynamic_pool_filters(filters: dict) -> dict:
    return validate_dynamic_pool_filters(filters)


def save_dynamic_backtest_universe_pool(
    name: str, filters: dict, pool_id: str | None = None,
) -> dict:
    return _get_dynamic_backtest_pool_service().save_rule(name, filters, pool_id)


def evaluate_dynamic_backtest_universe(
    pool_id: str, snapshot_date: str, persist: bool = False,
) -> dict | None:
    return _get_dynamic_backtest_pool_service().evaluate(
        pool_id, snapshot_date, persist,
    )


def capture_dynamic_backtest_universe_pools(snapshot_date: str) -> dict:
    return _get_dynamic_backtest_pool_service().capture_all(snapshot_date)


_backtest_pool_repository: SQLiteV1BacktestPoolRepository | None = None


def _get_backtest_pool_repository() -> SQLiteV1BacktestPoolRepository:
    global _backtest_pool_repository
    if _backtest_pool_repository is None:
        _backtest_pool_repository = _repository_factory.backtest_pools()
    return _backtest_pool_repository


def save_backtest_universe_pool(name: str, codes: list[str],
                                pool_id: str | None = None) -> dict:
    return _get_backtest_pool_repository().save_backtest_universe_pool(name, codes, pool_id)

def list_backtest_universe_pools() -> list[dict]:
    return _get_backtest_pool_repository().list_backtest_universe_pools()

def get_backtest_universe_pool(pool_id: str,
                               as_of_date: str | None = None) -> dict | None:
    return _get_backtest_pool_repository().get_backtest_universe_pool(pool_id, as_of_date)

def list_backtest_universe_pool_snapshots(pool_id: str, start_date: str,
                                          end_date: str) -> list[dict]:
    return _get_backtest_pool_repository().list_backtest_universe_pool_snapshots(
        pool_id, start_date, end_date,
    )

def list_bond_daily_trading_dates(start_date: str, end_date: str) -> list[str]:
    return _get_backtest_pool_repository().list_bond_daily_trading_dates(start_date, end_date)

def delete_backtest_universe_pool(pool_id: str) -> bool:
    return _get_backtest_pool_repository().delete_backtest_universe_pool(pool_id)

def list_backtest_universe_codes(status: str = "active") -> dict:
    return _get_backtest_pool_repository().list_backtest_universe_codes(status)


_bond_query_repository: SQLiteV1BondQueryRepository | None = None


def _get_bond_query_repository() -> SQLiteV1BondQueryRepository:
    global _bond_query_repository
    if _bond_query_repository is None:
        _bond_query_repository = _repository_factory.bond_queries()
    return _bond_query_repository


def bond_daily_coverage_range(start_date: str, end_date: str,
                              status: str = "active",
                              codes: list[str] | None = None) -> dict:
    return _get_bond_query_repository().bond_daily_coverage_range(
        start_date, end_date, status, codes,
    )


def search_bond_profiles(q: str = "", status: str = "active",
                         page: int = 1, page_size: int = 50) -> dict:
    return _get_bond_query_repository().search_bond_profiles(
        q, status, page, page_size,
    )


def bond_daily_coverage(status: str = "active") -> dict:
    return _get_bond_query_repository().bond_daily_coverage(status)
