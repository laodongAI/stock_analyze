"""本地沉淀层（SQLite）：转债清单/正股映射/板块归属/日线与分钟线历史。

原则：
  - 清单、映射、板块、日线：每日最多抓一次，其余时间直接读本地；
  - 分钟线：交易时段实时抓取并逐日沉淀（数据源只给约4~5天，靠本地累积深度）；
  - 非交易时段分钟线也直接读本地，不再重复抓历史。
"""
import io
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta

import pandas as pd

from infrastructure.cache import local_ttl as _local_ttl
from infrastructure.persistence.sqlite import v1_database as _v1_database
from .log import get_logger
from .performance import timed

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
# 模块日志器
log = get_logger("store")



def _exchange_local_datetime(now: datetime | None = None) -> datetime:
    """将当前/传入时间统一解释为中国交易所本地时间。"""
    from zoneinfo import ZoneInfo

    exchange_tz = ZoneInfo("Asia/Shanghai")
    current = now if now is not None else datetime.now(exchange_tz)
    if current.tzinfo is None:
        return current.replace(tzinfo=exchange_tz)
    return current.astimezone(exchange_tz)


def is_trading_time(now: datetime | None = None) -> bool:
    current = _exchange_local_datetime(now)
    if not is_trading_day(current.date()):
        return False
    t = current.hour * 100 + current.minute
    return (930 <= t <= 1130) or (1300 <= t <= 1500)


def in_opening_window(now: datetime | None = None) -> bool:
    """开盘15分钟观察期（9:30~9:45），始终按 Asia/Shanghai 判断。"""
    current = _exchange_local_datetime(now)
    t = current.hour * 100 + current.minute
    return 930 <= t < 945


def last_trading_day(now: datetime | None = None) -> date:
    """最近一个已收盘的交易日（15:00 后算当天；按交易所时区跳过节假日）。"""
    current = _exchange_local_datetime(now)
    d = current.date()
    if not (is_trading_day(d) and current.time() >= dtime(15, 0)):
        d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def _conn() -> sqlite3.Connection:
    """Compatibility entry point to the Infrastructure-owned V1 store connection."""
    return _v1_database.get_connection(DB_PATH)


def connect() -> sqlite3.Connection:
    """本线程的沉淀库连接（WAL，建表幂等）。跨模块统一入口。"""
    return _conn()


def row_to_dict(columns, row):
    """把一行 SQLite 查询结果按列名映射为字典（审计 C15）。

    统一替代各模块散落的 ``dict(zip(columns, row))``：集中处理行列对应，
    列名与结果列数不一致时直接报错（属于编程错误，不能静默截断）。

    参数:
        columns: 列名序列，必须与 SELECT 的字段顺序严格一致。
        row: 单行查询结果（元组）；None 表示没有命中。
    返回:
        列名到值的字典；row 为 None 时返回 None。
    """
    if row is None:
        return None
    if len(columns) != len(row):
        raise ValueError(f"列名数({len(columns)})与结果列数({len(row)})不一致，请检查 SELECT 字段")
    return dict(zip(columns, row, strict=False))


def checkpoint():
    """把 WAL 合并回主库并截断 wal 文件（审计 B14：store.db-wal 长期不 checkpoint 会涨到数 MB）。"""
    try:
        row = _conn().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        log.debug("WAL checkpoint 完成：%s", row)
    except Exception as exc:
        log.warning("WAL checkpoint 失败：%s", exc)


# ---------------- 交易日历（审计 B7） ----------------
# is_trading_time 原先只判周末：法定节假日会把实盘闸门误放开。
# 日历从交易所交易日历接口拉一次（进程内缓存，失败自动退化为仅周末判断）。
_calendar_loaded = False
_calendar_holidays: set[str] = set()   # 工作日中的休市日（ISO 日期串）
_calendar_lock = threading.Lock()


def refresh_trading_calendar() -> bool:
    """加载交易日历到进程内（幂等，已在加载直接返回 True）。

    成功返回 True；接口失败/超时返回 False，闸门退化为「仅周末」判断
    （与旧行为一致，不会比修复前更差）。
    """
    global _calendar_loaded, _calendar_holidays
    if _calendar_loaded:
        return True
    with _calendar_lock:
        if _calendar_loaded:
            return True
        try:
            import akshare as ak
            # akshare 1.20.44 起 tool_trade_date_hist_sina 更名 calendar_trade_date_hist_sina
            calendar_hist = (getattr(ak, "calendar_trade_date_hist_sina", None)
                             or getattr(ak, "tool_trade_date_hist_sina"))
            df = calendar_hist()
            trade_days = {str(d) for d in df["trade_date"]}
            # 全部工作日 - 交易日 = 节假日调休休市日（含 2024 前后一年，覆盖今天±1年）
            holidays = set()
            d = date(2024, 1, 1)
            end = date.today() + timedelta(days=400)
            while d <= end:
                if d.weekday() < 5 and d.isoformat() not in trade_days:
                    holidays.add(d.isoformat())
                d += timedelta(days=1)
            _calendar_holidays = holidays
            _calendar_loaded = True
            log.info("交易日历已加载：休市工作日 %d 个", len(holidays))
            return True
        except Exception as exc:
            log.warning("交易日历加载失败，节假日暂时退化为按周末判断：%s", exc)
            return False


def is_trading_day(d: date) -> bool:
    """某日是否交易日：有日历按日历（周末+节假日），无日历按周末。"""
    if d.weekday() >= 5:
        return False
    if _calendar_loaded and d.isoformat() in _calendar_holidays:
        return False
    return True


def is_calendar_loaded() -> bool:
    """交易日历是否已加载成功（供 /health 展示降级状态）。"""
    return _calendar_loaded


from infrastructure.persistence.repositories.v1_universe import (
    SQLiteV1UniverseRepository,
)

_universe_repository: SQLiteV1UniverseRepository | None = None


def _get_universe_repository() -> SQLiteV1UniverseRepository:
    global _universe_repository
    if _universe_repository is None:
        _universe_repository = SQLiteV1UniverseRepository(lambda: _conn())
    return _universe_repository


def fetched_today(key: str) -> bool:
    return _get_universe_repository().fetched_today(key)


def mark_fetched(key: str):
    return _get_universe_repository().mark_fetched(key)


def save_universe(comp: pd.DataFrame):
    """比价表全量 -> 转债清单+正股映射，每日只写一次；行业从已有磁盘缓存补。"""
    if fetched_today("universe"):
        return
    import json
    ind_path = os.path.join(CACHE_DIR, "stock_industry.json")
    industries = {}
    if os.path.exists(ind_path):
        with open(ind_path, encoding="utf-8") as f:
            industries = json.load(f)
    now = datetime.now().isoformat(timespec="seconds")
    rows = [(str(r["code"]), str(r["name"]), str(r.get("stock_code") or ""),
             str(r.get("stock_name") or ""), industries.get(str(r.get("stock_code") or "")),
             None if pd.isna(r.get("convert_price")) else float(r["convert_price"]), now)
            for _, r in comp.iterrows()]
    repository = _get_universe_repository()
    repository.upsert_universe(rows, date.today().isoformat())
    repository.mark_fetched("universe")


def load_universe() -> pd.DataFrame:
    return _get_universe_repository().load_universe()


from infrastructure.persistence.repositories.v1_bond_profiles import (
    SQLiteV1BondProfileRepository,
)

_bond_profile_repository: SQLiteV1BondProfileRepository | None = None


def _get_bond_profile_repository() -> SQLiteV1BondProfileRepository:
    global _bond_profile_repository
    if _bond_profile_repository is None:
        _bond_profile_repository = SQLiteV1BondProfileRepository(lambda: _conn())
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


from infrastructure.persistence.repositories.v1_market_bars import (
    MINUTE_RETAIN_DAYS,
    SQLiteV1MarketBarRepository,
)

_market_bar_repository: SQLiteV1MarketBarRepository | None = None


def _get_market_bar_repository() -> SQLiteV1MarketBarRepository:
    global _market_bar_repository
    if _market_bar_repository is None:
        _market_bar_repository = SQLiteV1MarketBarRepository(lambda: _conn())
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
    """撮合前成交量口径闸门；缺少任一可信元数据时必须拒绝参与率计算。"""
    if hasattr(metadata, "to_dict"):
        metadata = metadata.to_dict()
    if not isinstance(metadata, dict):
        return {"trusted": False, "reason": "成交量元数据缺失"}
    source = str(metadata.get("volume_source") or metadata.get("source") or "").strip()
    unit = str(metadata.get("volume_unit") or metadata.get("unit") or "").strip()
    mode = str(metadata.get("volume_mode") or metadata.get("mode") or "").strip()
    period = str(metadata.get("volume_period") or metadata.get("period") or "").strip()
    # sina_kline：新浪 K 线经 sina_source.to_em_volume 换算后与东财同为「手/单根Bar」
    # （2026-11-25 逐根实测核对，见 tests/test_sina_source.py）
    allowed_sources = {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}
    if source not in allowed_sources:
        return {"trusted": False, "reason": "成交量来源未知或不在可信来源白名单"}
    if unit != "手":
        return {"trusted": False, "reason": "成交量单位未知或非手"}
    if mode != "per_bar":
        return {"trusted": False, "reason": "成交量不是已确认的单根Bar口径"}
    if not period or (expected_period is not None and period != str(expected_period)):
        return {"trusted": False, "reason": "成交量周期缺失或与撮合Bar周期不一致"}
    return {"trusted": True, "reason": None, "source": source,
            "unit": unit, "mode": mode, "period": period}


@timed("db.merge_minute")
def merge_minute(asset: str, code: str, period: str, df: pd.DataFrame,
                 volume_metadata: dict | None = None):
    return _get_market_bar_repository().merge_minute(
        asset, code, period, df, volume_metadata
    )


@timed("db.load_minute")
def load_minute(asset: str, code: str, period: str) -> pd.DataFrame:
    return _get_market_bar_repository().load_minute(asset, code, period)


from infrastructure.persistence.repositories.v1_snapshots import (
    SQLiteV1SnapshotRepository,
)

_snapshot_repository: SQLiteV1SnapshotRepository | None = None


def _get_snapshot_repository() -> SQLiteV1SnapshotRepository:
    global _snapshot_repository
    if _snapshot_repository is None:
        _snapshot_repository = SQLiteV1SnapshotRepository(lambda: _conn())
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
    global _status_cache
    now = time.time()
    if _status_cache and now - _status_cache[0] < 30:
        return _status_cache[1]
    c = _conn()

    def q(sql):
        return c.execute(sql).fetchone()[0]

    out = {"bonds": q("SELECT COUNT(*) FROM universe"),
           "mapped": q("SELECT COUNT(*) FROM universe WHERE stock_code IS NOT NULL AND stock_code!=''"),
           "industries": q("SELECT COUNT(*) FROM universe WHERE industry IS NOT NULL AND industry!=''"),
           "sectors": q("SELECT COUNT(DISTINCT code) FROM daily_bar WHERE asset='sector'"),
           "daily_bars": q("SELECT COUNT(*) FROM daily_bar"),
           "minute_bars": q("SELECT COUNT(*) FROM minute_bar"),
           "db_mb": round(os.path.getsize(DB_PATH) / 1e6, 1) if os.path.exists(DB_PATH) else 0,
           **tick_status()}
    _status_cache = (now, out)
    return out


# ---------------- 全市场行情 tick（10 秒同步追加，用户 2026-11-17） ----------------
# 保留期下限：更早的数据允许清理（保证「最少保留 100 天」），调大可永久保留
TICK_RETAIN_DAYS = 100


from infrastructure.persistence.repositories.v1_market_ticks import (
    SQLiteV1MarketTickRepository,
)

_market_tick_repository: SQLiteV1MarketTickRepository | None = None


def _get_market_tick_repository() -> SQLiteV1MarketTickRepository:
    global _market_tick_repository
    if _market_tick_repository is None:
        _market_tick_repository = SQLiteV1MarketTickRepository(lambda: _conn())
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


from infrastructure.persistence.repositories.v1_fusion_strategies import (
    SQLiteV1FusionStrategyRepository,
)

_fusion_strategy_repository: SQLiteV1FusionStrategyRepository | None = None


def _get_fusion_strategy_repository() -> SQLiteV1FusionStrategyRepository:
    global _fusion_strategy_repository
    if _fusion_strategy_repository is None:
        _fusion_strategy_repository = SQLiteV1FusionStrategyRepository(lambda: _conn())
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


from infrastructure.persistence.repositories.v1_sync_state import (
    SQLiteV1SyncStateRepository,
)

_sync_state_repository: SQLiteV1SyncStateRepository | None = None


def _get_sync_state_repository() -> SQLiteV1SyncStateRepository:
    global _sync_state_repository
    if _sync_state_repository is None:
        _sync_state_repository = SQLiteV1SyncStateRepository(lambda: _conn())
    return _sync_state_repository


def save_sync_state(name: str, state: dict):
    return _get_sync_state_repository().save_sync_state(name, state)


def load_sync_state(name: str) -> dict | None:
    return _get_sync_state_repository().load_sync_state(name)


@timed("db.market_tick_health")
def market_tick_health() -> dict:
    return _get_market_tick_repository().market_tick_health()


def tick_status() -> dict:
    """tick 同步状态（/api/overview 的 store 字段展示；读 sync_state 单行，不打大表）。"""
    st = load_sync_state("market_tick") or {}
    return {"tick_last_ts": st.get("last_ts"),
            "tick_last_rows": st.get("last_rows", 0),
            "tick_total_rows": st.get("total_rows", 0),
            "tick_retain_days": TICK_RETAIN_DAYS}



_DYNAMIC_POOL_FIELDS = {
    "price": "收盘价",
    "premium": "转股溢价率",
    "amount": "成交额",
    "remaining_days": "剩余期限天数",
    "issue_scale": "发行规模",
}
_DYNAMIC_POOL_FILTER_KEYS = set(_DYNAMIC_POOL_FIELDS) | {"ratings"}


def _validate_dynamic_pool_filters(filters: dict) -> dict:
    """校验动态池条件；未知字段拒绝，防止前端误传后静默忽略。"""
    if not isinstance(filters, dict) or not filters:
        raise ValueError("动态池至少需要设置一项筛选条件")
    unknown = set(filters) - _DYNAMIC_POOL_FILTER_KEYS
    if unknown:
        raise ValueError("不支持的动态池条件：" + "、".join(sorted(unknown)))
    clean = {}
    for field in _DYNAMIC_POOL_FIELDS:
        if field not in filters:
            continue
        spec = filters[field]
        if not isinstance(spec, dict) or not ({"min", "max"} & set(spec)):
            raise ValueError(f"{_DYNAMIC_POOL_FIELDS[field]}需设置最小值或最大值")
        item = {}
        for bound in ("min", "max"):
            if bound in spec and spec[bound] is not None:
                try:
                    value = float(spec[bound])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{_DYNAMIC_POOL_FIELDS[field]}范围必须为数字") from exc
                if not math.isfinite(value):
                    raise ValueError(f"{_DYNAMIC_POOL_FIELDS[field]}范围必须为有限数字")
                item[bound] = value
        if "min" in item and "max" in item and item["min"] > item["max"]:
            raise ValueError(f"{_DYNAMIC_POOL_FIELDS[field]}最小值不能大于最大值")
        clean[field] = item
    if "ratings" in filters:
        ratings = filters["ratings"]
        if not isinstance(ratings, list) or not ratings:
            raise ValueError("评级筛选必须是非空数组")
        clean["ratings"] = list(dict.fromkeys(str(x).strip().upper() for x in ratings if str(x).strip()))
        if not clean["ratings"]:
            raise ValueError("评级筛选必须至少包含一个评级")
    return clean


def save_dynamic_backtest_universe_pool(name: str, filters: dict,
                                        pool_id: str | None = None) -> dict:
    """保存动态标的池规则；规则变更不覆盖已有历史快照。"""
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("标的池名称不能为空且不能超过80个字符")
    clean_filters = _validate_dynamic_pool_filters(filters)
    now = datetime.now().isoformat(timespec="seconds")
    pool_id = pool_id or uuid.uuid4().hex
    with _conn() as conn:
        exists = conn.execute(
            "SELECT created_at FROM backtest_universe_pool WHERE id=?", (pool_id,)
        ).fetchone()
        created_at = exists[0] if exists else now
        try:
            conn.execute(
                """INSERT INTO backtest_universe_pool
                   (id,name,pool_type,codes_json,filters_json,created_at,updated_at)
                   VALUES(?,?,'dynamic','[]',?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                     pool_type='dynamic',filters_json=excluded.filters_json,
                     updated_at=excluded.updated_at""",
                (pool_id, name, json.dumps(clean_filters, ensure_ascii=False), created_at, now),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("标的池名称已存在，请更换名称") from exc
    return get_backtest_universe_pool(pool_id)


def evaluate_dynamic_backtest_universe(pool_id: str, snapshot_date: str,
                                       persist: bool = False) -> dict:
    """按指定交易日的当日行情和当前档案快照条件评估动态池。

    历史查询只允许读已保存快照；本函数只供当天预览/收盘捕获调用。
    缺少当日行情的指标按 unknown 处理，不回退到今天或其他日期。
    """
    try:
        day = date.fromisoformat(snapshot_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("动态池日期必须使用 YYYY-MM-DD") from exc
    pool = _conn().execute(
        "SELECT id,name,pool_type,filters_json FROM backtest_universe_pool WHERE id=?",
        (pool_id,),
    ).fetchone()
    if not pool:
        return None
    if pool[2] != "dynamic":
        raise ValueError("该标的池不是动态池")
    filters = _validate_dynamic_pool_filters(json.loads(pool[3] or "{}"))
    day_start = day.isoformat() + " 00:00:00"
    day_end = (day + timedelta(days=1)).isoformat() + " 00:00:00"
    rows = _conn().execute(
        """SELECT p.code,p.name,p.status,p.listing_date,p.delist_date,p.expire_date,
                  p.rating,p.issue_scale,
                  COALESCE(db.close,mt.price) AS price,mt.amount,mt.premium,
                  mt.ts AS market_as_of,db.date AS bar_date
           FROM bond_profile p
           LEFT JOIN daily_bar db ON db.asset='bond' AND db.code=p.code AND db.date=?
           LEFT JOIN market_tick mt ON mt.code=p.code AND mt.ts=(
             SELECT MAX(mt2.ts) FROM market_tick mt2
             WHERE mt2.code=p.code AND mt2.ts>=? AND mt2.ts<?)
           WHERE (p.status!='delisted' OR p.delist_date IS NOT NULL)
             AND (p.listing_date IS NULL OR p.listing_date<=?)
             AND (p.delist_date IS NULL OR p.delist_date>?)
             AND (p.expire_date IS NULL OR p.expire_date>=?)
           ORDER BY p.code""",
        (day.isoformat(), day_start, day_end, day.isoformat(), day.isoformat(), day.isoformat()),
    ).fetchall()
    selected, metrics, unknown = [], {}, {}
    for row in rows:
        code,name,status,listing,delist,expire,rating,scale,price,amount,premium,market_as_of,bar_date = row
        try:
            remaining = (date.fromisoformat(expire) - day).days if expire else None
        except ValueError:
            remaining = None
        values = {"price": price, "amount": amount, "premium": premium,
                  "remaining_days": remaining, "issue_scale": scale}
        reasons = []
        matched = True
        for field, spec in filters.items():
            if field == "ratings":
                if not rating:
                    reasons.append(field)
                    matched = False
                elif str(rating).strip().upper() not in spec:
                    matched = False
                continue
            value = values.get(field)
            if value is None:
                reasons.append(field)
                matched = False
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                reasons.append(field)
                matched = False
                continue
            if ("min" in spec and number < spec["min"]) or ("max" in spec and number > spec["max"]):
                matched = False
        if reasons:
            for field in reasons:
                unknown[field] = unknown.get(field, 0) + 1
        if matched:
            selected.append(code)
            metrics[code] = {
                "name": name, "rating": rating, **values,
                "market_as_of": market_as_of, "bar_date": bar_date,
            }
    complete = bool(rows) and not unknown
    result = {
        "id": pool[0], "name": pool[1], "pool_type": "dynamic",
        "snapshot_date": day.isoformat(), "codes": selected,
        "count": len(selected), "candidate_count": len(rows),
        "unknown_metrics": unknown, "filters": filters,
        "metrics": metrics, "snapshot_available": complete,
        "snapshot_complete": complete,
    }
    if persist and complete:
        now = datetime.now().isoformat(timespec="seconds")
        with _conn() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO backtest_universe_pool_snapshot
                   (pool_id,snapshot_date,captured_at,codes_json,source,filters_json,metrics_json)
                   VALUES(?,?,?,?,?,?,?)""",
                (pool_id, day.isoformat(), now,
                 json.dumps(selected, ensure_ascii=False), "dynamic_eod",
                 json.dumps(filters, ensure_ascii=False),
                 json.dumps(metrics, ensure_ascii=False)),
            )
        result.update({"captured_at": now, "snapshot_source": "dynamic_eod"})
    return result


def capture_dynamic_backtest_universe_pools(snapshot_date: str) -> dict:
    """为所有动态池捕获指定交易日收盘快照；无当日候选行情时跳过。"""
    pool_ids = [row[0] for row in _conn().execute(
        "SELECT id FROM backtest_universe_pool WHERE pool_type='dynamic' ORDER BY id"
    ).fetchall()]
    captured, skipped, errors = [], [], []
    for pool_id in pool_ids:
        try:
            result = evaluate_dynamic_backtest_universe(pool_id, snapshot_date, persist=True)
            if result and result["snapshot_available"]:
                captured.append({"id": pool_id, "count": result["count"]})
            else:
                skipped.append(pool_id)
        except Exception as exc:
            errors.append({"id": pool_id, "error": str(exc)[:200]})
    return {"date": snapshot_date, "captured": captured, "skipped": skipped, "errors": errors}


from infrastructure.persistence.repositories.v1_backtest_pools import (
    SQLiteV1BacktestPoolRepository,
)

_backtest_pool_repository: SQLiteV1BacktestPoolRepository | None = None


def _get_backtest_pool_repository() -> SQLiteV1BacktestPoolRepository:
    global _backtest_pool_repository
    if _backtest_pool_repository is None:
        _backtest_pool_repository = SQLiteV1BacktestPoolRepository(lambda: _conn())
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


from infrastructure.persistence.repositories.v1_bond_queries import (
    SQLiteV1BondQueryRepository,
)

_bond_query_repository: SQLiteV1BondQueryRepository | None = None


def _get_bond_query_repository() -> SQLiteV1BondQueryRepository:
    global _bond_query_repository
    if _bond_query_repository is None:
        _bond_query_repository = SQLiteV1BondQueryRepository(
            connection_factory=lambda: _conn(),
            is_trading_day=is_trading_day,
            is_calendar_loaded=is_calendar_loaded,
            last_trading_day=last_trading_day,
            row_to_dict=row_to_dict,
        )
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
