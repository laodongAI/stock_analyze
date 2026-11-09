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
from datetime import date, datetime, time as dtime, timedelta

import pandas as pd

from . import cache as _cache
from .log import get_logger

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data_cache")
DB_PATH = os.path.join(CACHE_DIR, "store.db")
_local = threading.local()
# L1 进程内缓存：key -> (写入时间戳, 值)，命中率远高于 Redis，作为第一层
_ttl_cache = {}
# 保护 _ttl_cache 的线程锁
_ttl_lock = threading.Lock()
# 单飞锁：同 key 并发未命中时只放一个线程去真实抓取，其余等它回填（防 TTL 到期瞬间重复抓取）
_inflight: dict = {}
_status_cache = None
# 模块日志器
log = get_logger("store")


def ttl(key: str, seconds: float, fn):
    """带过期的取数：L1 内存命中直接返回，否则调用 fn 取数并写回 L1 + L2(Redis)。

    参数:
        key: 缓存键名，需在全局唯一（如 bond_spot / comparison）。
        seconds: 过期秒数。
        fn: 无参取数函数，仅在缓存未命中时执行。
    返回:
        fn 的返回值，或缓存中的值。
    """
    # 第一层：进程内缓存，避免任何序列化与网络开销
    now = time.time()
    with _ttl_lock:
        hit = _ttl_cache.get(key)
        if hit and now - hit[0] < seconds:
            return hit[1]
        gate = _inflight.setdefault(key, threading.Lock())
    with gate:  # 同 key 并发只放一个进来；等锁期间别人可能已回填
        with _ttl_lock:
            hit = _ttl_cache.get(key)
            if hit and time.time() - hit[0] < seconds:
                return hit[1]
        # 第二层：Redis，仅在 L1 未命中时尝试（例如服务刚重启）
        cached = _cache.cache_get(key)
        if cached is not _cache.MISS:
            with _ttl_lock:
                _ttl_cache[key] = (time.time(), cached)
            return cached
        # 两层都未命中：执行真实取数，并回写两层缓存（命中/回填不记日志：高频路径，避免刷屏）
        val = fn()
        with _ttl_lock:
            _ttl_cache[key] = (time.time(), val)
        _cache.cache_set(key, val, seconds)
        return val


def ttl_get(key: str):
    """读取最近一次TTL缓存的值（不触发抓取，可能略过期）；无缓存返回None。

    参数:
        key: 缓存键名。
    返回:
        最近一次缓存值，或 None。
    """
    with _ttl_lock:
        hit = _ttl_cache.get(key)
    if hit:
        return hit[1]
    # L1 没有时，重启后可从 Redis 恢复上一次的结果
    cached = _cache.cache_get(key)
    return None if cached is _cache.MISS else cached


def is_trading_time(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    t = now.hour * 100 + now.minute
    return (930 <= t <= 1130) or (1300 <= t <= 1500)


def last_trading_day(now: datetime | None = None) -> date:
    """最近一个已收盘的交易日（工作日15:00后算当天，否则回退；不含节假日表）。"""
    now = now or datetime.now()
    d = now.date()
    if not (now.weekday() < 5 and now.time() >= dtime(15, 0)):
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS universe(
          code TEXT PRIMARY KEY, name TEXT, stock_code TEXT, stock_name TEXT,
          industry TEXT, convert_price REAL, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS universe_snapshot(date TEXT PRIMARY KEY, count INTEGER);
        CREATE TABLE IF NOT EXISTS daily_bar(
          asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, PRIMARY KEY(asset, code, date));
        CREATE TABLE IF NOT EXISTS minute_bar(
          asset TEXT, code TEXT, period TEXT, dt TEXT, open REAL, high REAL,
          low REAL, close REAL, volume REAL, PRIMARY KEY(asset, code, period, dt));
        CREATE TABLE IF NOT EXISTS fetch_log(key TEXT PRIMARY KEY, last_date TEXT);
        """)
        _local.conn = conn
    return conn


def fetched_today(key: str) -> bool:
    row = _conn().execute("SELECT last_date FROM fetch_log WHERE key=?", (key,)).fetchone()
    return bool(row and row[0] == date.today().isoformat())


def mark_fetched(key: str):
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO fetch_log VALUES (?,?)", (key, date.today().isoformat()))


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
    with _conn() as c:
        c.executemany("""INSERT INTO universe VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(code) DO UPDATE SET name=excluded.name,
              stock_code=excluded.stock_code, stock_name=excluded.stock_name,
              convert_price=excluded.convert_price, updated_at=excluded.updated_at,
              industry=COALESCE(universe.industry, excluded.industry)""", rows)
        c.execute("INSERT OR REPLACE INTO universe_snapshot VALUES (?,?)",
                  (date.today().isoformat(), len(rows)))
    mark_fetched("universe")


def load_universe() -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM universe", _conn())


def set_industry(stock_code: str, industry: str):
    with _conn() as c:
        c.execute("UPDATE universe SET industry=? WHERE stock_code=?", (industry, stock_code))


def merge_daily(asset: str, code: str, df: pd.DataFrame):
    if df.empty:
        return
    rows = [(asset, code, d.strftime("%Y-%m-%d"), float(r["open"]), float(r["high"]),
             float(r["low"]), float(r["close"]), float(r["volume"]))
            for _, r in df.iterrows() for d in [pd.Timestamp(r["date"])]]
    with _conn() as c:
        c.executemany("INSERT OR REPLACE INTO daily_bar VALUES (?,?,?,?,?,?,?,?)", rows)


def load_daily(asset: str, code: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT date,open,close,high,low,volume FROM daily_bar WHERE asset=? AND code=? ORDER BY date",
        _conn(), params=(asset, code))
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    return df


def merge_minute(asset: str, code: str, period: str, df: pd.DataFrame):
    if df.empty:
        return
    rows = [(asset, code, period, t.strftime("%Y-%m-%d %H:%M:%S"), float(r["open"]),
             float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"]))
            for _, r in df.iterrows() for t in [pd.Timestamp(r["datetime"])]]
    with _conn() as c:
        c.executemany("INSERT OR REPLACE INTO minute_bar VALUES (?,?,?,?,?,?,?,?,?)", rows)


def load_minute(asset: str, code: str, period: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT dt,open,close,high,low,volume FROM minute_bar WHERE asset=? AND code=? AND period=? ORDER BY dt",
        _conn(), params=(asset, code, period))
    if df.empty:
        return df
    df = df.rename(columns={"dt": "datetime"})
    df["datetime"] = pd.to_datetime(df["datetime"])
    df["date"] = df["datetime"].dt.normalize()
    return df


def status() -> dict:
    global _status_cache
    now = time.time()
    if _status_cache and now - _status_cache[0] < 30:
        return _status_cache[1]
    c = _conn()
    q = lambda sql: c.execute(sql).fetchone()[0]
    out = {"bonds": q("SELECT COUNT(*) FROM universe"),
           "mapped": q("SELECT COUNT(*) FROM universe WHERE stock_code IS NOT NULL AND stock_code!=''"),
           "industries": q("SELECT COUNT(*) FROM universe WHERE industry IS NOT NULL AND industry!=''"),
           "sectors": q("SELECT COUNT(DISTINCT code) FROM daily_bar WHERE asset='sector'"),
           "daily_bars": q("SELECT COUNT(*) FROM daily_bar"),
           "minute_bars": q("SELECT COUNT(*) FROM minute_bar"),
           "db_mb": round(os.path.getsize(DB_PATH) / 1e6, 1) if os.path.exists(DB_PATH) else 0}
    _status_cache = (now, out)
    return out