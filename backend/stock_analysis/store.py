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

from infrastructure.persistence.sqlite import connect_sqlite

from infrastructure.cache import redis_cache as _cache
from .log import get_logger
from .performance import timed

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache")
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


# 同 key 并发取数的等待上限（秒）：持有者的取数有 FETCH_TIMEOUT 兜底，
# 等待者超时报错而不是无限挂住 HTTP 请求（审计 B6）
GATE_TIMEOUT = 20.0

# 数据库结构迁移锁：线程锁保护本进程内首次连接；SQLite BEGIN IMMEDIATE
# 再负责跨进程串行化，避免多个线程/进程同时检查并添加同一列。
_schema_migration_lock = threading.Lock()


def ttl(key: str, seconds: float, fn, force: bool = False):
    """带过期的取数：L1 内存命中直接返回，否则调用 fn 取数并写回 L1 + L2(Redis)。

    参数:
        key: 缓存键名，需在全局唯一（如 bond_spot / comparison）。
        seconds: 过期秒数。
        fn: 无参取数函数，仅在缓存未命中时执行。
        force: True 时跳过 L1/Redis 读（必真实取数），但仍走单飞门闩并写穿两层缓存
               ——10 秒同步线程用它驱动全市场行情，普通读者继续吃缓存（stale-while-revalidate）。
    返回:
        fn 的返回值，或缓存中的值。
    异常:
        TimeoutError: 等待同 key 的并发取数超过 GATE_TIMEOUT（调用方可降级返回旧值）。
    """
    # 第一层：进程内缓存，避免任何序列化与网络开销
    now = time.time()
    if not force:
        with _ttl_lock:
            hit = _ttl_cache.get(key)
            if hit and now - hit[0] < seconds:
                return hit[1]
    with _ttl_lock:
        gate = _inflight.setdefault(key, threading.Lock())
    if not gate.acquire(timeout=GATE_TIMEOUT):
        # 同 key 并发只放一个进来；等锁超时说明持有者取数异常缓慢，快速失败而非挂死请求
        raise TimeoutError(f"缓存键 {key} 正在被其它请求刷新，等待 {GATE_TIMEOUT:.0f}s 超时")
    try:  # 等锁期间别人可能已回填
        if not force:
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
        _cache.cache_set(key, val, max(seconds, 1))
        return val
    finally:
        gate.release()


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


def ttl_age(key: str) -> float | None:
    """缓存值的年龄（秒，审计 B9）；无缓存返回 None。

    接口层可用它返回 as_of/stale_seconds，让前端区分「实时数据」与
    「上次成功抓取的陈旧数据」。
    """
    with _ttl_lock:
        hit = _ttl_cache.get(key)
        if hit:
            return round(time.time() - hit[0], 1)
    return None


def ttl_put(key: str, val, seconds: float = 60):
    """直接回写缓存（不过取数）：quad SWR 后台重建完成后的回写口，
    写 L1 + L2（与 ttl() 的回写路径同构）。"""
    with _ttl_lock:
        _ttl_cache[key] = (time.time(), val)
    _cache.cache_set(key, val, max(seconds, 1))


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
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect_sqlite(DB_PATH, timeout=30, busy_timeout_ms=30000, row_factory=None)
        # 首次连接的 WAL 模式设置和基础建表也属于初始化临界区；
        # 仅锁 ALTER TABLE 不够，否则多个线程仍可能在 PRAGMA journal_mode 处相撞。
        with _schema_migration_lock:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
        CREATE TABLE IF NOT EXISTS universe(
          code TEXT PRIMARY KEY, name TEXT, stock_code TEXT, stock_name TEXT,
          industry TEXT, convert_price REAL, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS bond_profile(
          code TEXT PRIMARY KEY,
          name TEXT,
          status TEXT DEFAULT 'active',     -- active 在市 / delisted 已退市
          listing_date TEXT, delist_date TEXT, expire_date TEXT,
          rating TEXT, issue_scale REAL, coupon_ir REAL, convert_price REAL,
          stock_code TEXT, stock_name TEXT, industry TEXT,
          updated_at TEXT);
        -- 只记录系统实际观测到的档案版本，不把当前字段回填成历史事实。
        CREATE TABLE IF NOT EXISTS bond_profile_history(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL, observed_at TEXT NOT NULL,
          source TEXT NOT NULL DEFAULT 'eastmoney_profile_sync',
          profile_json TEXT NOT NULL, change_fields_json TEXT NOT NULL DEFAULT '[]',
          fingerprint TEXT NOT NULL,
          UNIQUE(code, observed_at, fingerprint));
        CREATE INDEX IF NOT EXISTS idx_bond_profile_history_asof
          ON bond_profile_history(code, observed_at);
        -- 强赎/赎回/回售事件的公告版本；公告日和生效日分开保存。
        CREATE TABLE IF NOT EXISTS bond_profile_event_history(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL, event_type TEXT NOT NULL,
          event_status TEXT, announced_date TEXT, effective_date TEXT,
          last_trade_date TEXT, redemption_date TEXT,
          observed_at TEXT NOT NULL, source TEXT NOT NULL,
          raw_json TEXT NOT NULL DEFAULT '{}',
          UNIQUE(code,event_type,observed_at,source,raw_json));
        CREATE INDEX IF NOT EXISTS idx_bond_event_history_asof
          ON bond_profile_event_history(code, observed_at, event_type);
        CREATE TABLE IF NOT EXISTS universe_snapshot(date TEXT PRIMARY KEY, count INTEGER);
        CREATE TABLE IF NOT EXISTS backtest_universe_pool(
          id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
          pool_type TEXT NOT NULL DEFAULT 'static',
          codes_json TEXT NOT NULL, filters_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS backtest_universe_pool_snapshot(
          pool_id TEXT NOT NULL, snapshot_date TEXT NOT NULL,
          captured_at TEXT NOT NULL, codes_json TEXT NOT NULL,
          source TEXT NOT NULL DEFAULT 'manual',
          filters_json TEXT NOT NULL DEFAULT '{}',
          metrics_json TEXT NOT NULL DEFAULT '{}',
          PRIMARY KEY(pool_id,snapshot_date));
        CREATE TABLE IF NOT EXISTS daily_bar(
          asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, PRIMARY KEY(asset, code, date));
        CREATE TABLE IF NOT EXISTS minute_bar(
          asset TEXT, code TEXT, period TEXT, dt TEXT, open REAL, high REAL,
          low REAL, close REAL, volume REAL,
          volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT,
          PRIMARY KEY(asset, code, period, dt));
        CREATE TABLE IF NOT EXISTS fetch_log(key TEXT PRIMARY KEY, last_date TEXT);
        CREATE TABLE IF NOT EXISTS snapshot(
          name TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS selection_snapshot(
          snapshot_date TEXT NOT NULL,
          profile TEXT NOT NULL,
          capture_phase TEXT NOT NULL,
          captured_at TEXT NOT NULL,
          source_as_of TEXT,
          macro_json TEXT NOT NULL,
          weights_json TEXT NOT NULL,
          rows_json TEXT NOT NULL,
          PRIMARY KEY(snapshot_date, profile, capture_phase));
        -- 全市场行情逐次追加（用户 2026-11-17）：交易时段每 10 秒一轮全量快照，
        -- 带同步时间戳只增不改（追加模式）；(ts,code) 主键保证同秒幂等。
        CREATE TABLE IF NOT EXISTS market_tick(
          ts TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
          price REAL, chg_pct REAL, open REAL, high REAL, low REAL,
          volume REAL, amount REAL, premium REAL, convert_value REAL,
          convert_price REAL, stock_code TEXT, stock_price REAL, stock_chg REAL,
          trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL,
          PRIMARY KEY(ts, code));
        CREATE INDEX IF NOT EXISTS idx_tick_ts ON market_tick(ts);
        CREATE INDEX IF NOT EXISTS idx_tick_code_ts ON market_tick(code, ts);
        -- 同步线程状态（行情 tick 统计等）：毫秒级读，避免对大表 COUNT(*)
        CREATE TABLE IF NOT EXISTS sync_state(
          name TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fusion_strategy_version(
          strategy_id TEXT NOT NULL,
          version INTEGER NOT NULL,
          name TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '',
          config_json TEXT NOT NULL,
          execution_json TEXT NOT NULL,
          created_at TEXT NOT NULL,
          PRIMARY KEY(strategy_id, version));
        CREATE INDEX IF NOT EXISTS idx_fusion_strategy_created
          ON fusion_strategy_version(created_at);
            """)
        # 向后兼容迁移必须串行执行。不能在事务外先检查再 ALTER：
        # 多个首次连接线程可能同时看到列不存在，后执行者会报 duplicate column。
        # BEGIN IMMEDIATE 在检查前取得 SQLite 写锁；其他进程也必须等待本事务提交，
        # 等待结束后重新读取 table_info，因此不会依赖进程内锁覆盖跨进程场景。
        with _schema_migration_lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                tick_columns = {row[1] for row in conn.execute("PRAGMA table_info(market_tick)")}
                for column, column_type in (
                    ("trading_status", "TEXT"), ("market_phase", "TEXT"),
                    ("best_bid", "REAL"), ("best_ask", "REAL"),
                ):
                    if column not in tick_columns:
                        conn.execute(f"ALTER TABLE market_tick ADD COLUMN {column} {column_type}")
                        tick_columns.add(column)
                for column in ("volume_source", "volume_unit", "volume_mode", "volume_period"):
                    columns = {
                        row[1] for row in conn.execute("PRAGMA table_info(minute_bar)")
                    }
                    if column not in columns:
                        conn.execute(f"ALTER TABLE minute_bar ADD COLUMN {column} TEXT")
                snapshot_columns = {
                    row[1] for row in conn.execute(
                        "PRAGMA table_info(backtest_universe_pool_snapshot)")
                }
                for column in ("filters_json", "metrics_json"):
                    if column not in snapshot_columns:
                        conn.execute(
                            f"ALTER TABLE backtest_universe_pool_snapshot "
                            f"ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
                conn.commit()
            except Exception:
                conn.rollback()
                conn.close()
                raise
        _local.conn = conn
    return conn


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


def upsert_bond_profiles(rows: list[dict]) -> None:
    """批量 UPSERT 转债档案（sync_bond_profiles 用）：新增即插入，已存在则
    更新档案字段——industry 不被覆盖（板块同步独立维护）。"""
    import datetime as _dt
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        for r in rows:
            c.execute("""
              INSERT INTO bond_profile(code, name, status, listing_date, delist_date,
                expire_date, rating, issue_scale, coupon_ir, convert_price,
                stock_code, stock_name, industry, updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,COALESCE(
                (SELECT industry FROM bond_profile WHERE code=?), NULL), ?)
              ON CONFLICT(code) DO UPDATE SET
                name=excluded.name, status=excluded.status,
                listing_date=excluded.listing_date, delist_date=excluded.delist_date,
                expire_date=excluded.expire_date, rating=excluded.rating,
                issue_scale=excluded.issue_scale, coupon_ir=excluded.coupon_ir,
                convert_price=excluded.convert_price,
                stock_code=excluded.stock_code, stock_name=excluded.stock_name,
                updated_at=excluded.updated_at""",
                (r["code"], r["name"], r["status"], r["listing_date"], r["delist_date"],
                 r["expire_date"], r["rating"], r["issue_scale"], r["coupon_ir"],
                 r["convert_price"], r["stock_code"], r["stock_name"],
                 r["code"], now))
            # 同步源只证明 observed_at 时刻系统看到了这些值；不推断更早的生效日期。
            profile = {
                "code": str(r["code"]), "name": r.get("name"),
                "status": r.get("status") or "active",
                "listing_date": r.get("listing_date"), "delist_date": r.get("delist_date"),
                "expire_date": r.get("expire_date"), "rating": r.get("rating"),
                "issue_scale": r.get("issue_scale"), "coupon_ir": r.get("coupon_ir"),
                "convert_price": r.get("convert_price"),
                "stock_code": r.get("stock_code"), "stock_name": r.get("stock_name"),
            }
            encoded = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            import hashlib as _hashlib
            fingerprint = _hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            previous = c.execute(
                "SELECT profile_json FROM bond_profile_history WHERE code=? "
                "ORDER BY observed_at DESC,id DESC LIMIT 1", (profile["code"],)
            ).fetchone()
            if not previous or previous[0] != encoded:
                previous_profile = json.loads(previous[0]) if previous else {}
                changed = sorted(k for k, value in profile.items()
                                 if previous_profile.get(k) != value)
                c.execute(
                    """INSERT OR IGNORE INTO bond_profile_history
                       (code,observed_at,source,profile_json,change_fields_json,fingerprint)
                       VALUES(?,?,?,?,?,?)""",
                    (profile["code"], now, "eastmoney_profile_sync", encoded,
                     json.dumps(changed, ensure_ascii=False), fingerprint),
                )



def get_bond_profile_history(code: str, limit: int = 100) -> list[dict]:
    """返回实际观测到的档案版本；不补造历史记录。"""
    code = str(code).strip()
    if not code.isdigit() or len(code) != 6:
        raise ValueError("转债代码必须是6位数字")
    limit = max(1, min(int(limit), 500))
    rows = _conn().execute(
        """SELECT observed_at,source,profile_json,change_fields_json
           FROM bond_profile_history WHERE code=?
           ORDER BY observed_at DESC,id DESC LIMIT ?""", (code, limit)
    ).fetchall()
    return [{"observed_at": row[0], "source": row[1],
             "profile": json.loads(row[2]), "change_fields": json.loads(row[3])}
            for row in rows]


def get_bond_profile_as_of(code: str, as_of_date: str) -> dict | None:
    """按系统观测时间返回历史档案。无历史版本时返回 None，不回退当前档案。"""
    code = str(code).strip()
    try:
        cutoff = date.fromisoformat(str(as_of_date)).isoformat() + " 23:59:59"
    except ValueError as exc:
        raise ValueError("历史日期必须使用 YYYY-MM-DD") from exc
    row = _conn().execute(
        """SELECT observed_at,source,profile_json FROM bond_profile_history
           WHERE code=? AND observed_at<=? ORDER BY observed_at DESC,id DESC LIMIT 1""",
        (code, cutoff),
    ).fetchone()
    if not row:
        return None
    profile = json.loads(row[2])
    listing, delist = profile.get("listing_date"), profile.get("delist_date")
    if listing and listing > as_of_date:
        profile["historical_status"] = "not_listed"
    elif delist and delist <= as_of_date:
        profile["historical_status"] = "delisted"
    else:
        profile["historical_status"] = "active"
    return {"code": code, "as_of_date": as_of_date, "observed_at": row[0],
            "source": row[1], "profile": profile,
            "historical_evidence": "observed_version"}


def upsert_bond_profile_events(rows: list[dict], source: str) -> int:
    """写入强赎/赎回/回售事件公告版本；公告日期和生效日期不可混用。"""
    allowed = {"call", "redemption", "put", "resale"}
    inserted = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        for item in rows:
            code = str(item.get("code") or "").strip()
            event_type = str(item.get("event_type") or "").strip().lower()
            if len(code) != 6 or not code.isdigit() or event_type not in allowed:
                raise ValueError("事件代码或事件类型不合法")
            raw = item.get("raw") or {}
            c.execute(
                """INSERT OR IGNORE INTO bond_profile_event_history
                   (code,event_type,event_status,announced_date,effective_date,
                    last_trade_date,redemption_date,observed_at,source,raw_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (code,event_type,item.get("event_status"),item.get("announced_date"),
                 item.get("effective_date"),item.get("last_trade_date"),
                 item.get("redemption_date"),now,str(source)[:120],
                 json.dumps(raw,ensure_ascii=False,sort_keys=True)),
            )
            inserted += c.execute("SELECT changes()").fetchone()[0]
    return inserted


def get_bond_profile_events_as_of(code: str, as_of_date: str) -> list[dict]:
    """仅返回 as-of 当日之前已被系统观测到的事件公告版本。"""
    cutoff = date.fromisoformat(str(as_of_date)).isoformat() + " 23:59:59"
    rows = _conn().execute(
        """SELECT event_type,event_status,announced_date,effective_date,
                  last_trade_date,redemption_date,observed_at,source,raw_json
           FROM bond_profile_event_history
           WHERE code=? AND observed_at<=? ORDER BY observed_at,id""",
        (str(code).strip(),cutoff),
    ).fetchall()
    return [{"event_type":r[0],"event_status":r[1],"announced_date":r[2],
             "effective_date":r[3],"last_trade_date":r[4],"redemption_date":r[5],
             "observed_at":r[6],"source":r[7],"raw":json.loads(r[8])} for r in rows]


def update_profile_industry(stock_code: str, industry: str) -> None:
    """正股行业落档案表（sync_stock_industries 用）。"""
    with _conn() as c:
        c.execute("UPDATE bond_profile SET industry=? WHERE stock_code=?",
                  (industry, stock_code))


def upsert_industry_bulk(stock_industry: dict[str, str]) -> None:
    """行业映射批量落档案表（sync_stock_industries 尾部）：一次事务全量更新。"""
    with _conn() as c:
        c.executemany(
            "UPDATE bond_profile SET industry=? WHERE stock_code=?",
            [(ind, str(code).zfill(6)) for code, ind in stock_industry.items()])


def load_profile_industry_map() -> dict[str, str]:
    """{转债代码: 行业}（/api/bonds 板块过滤与列显示）。"""
    rows = _conn().execute(
        "SELECT code, industry FROM bond_profile WHERE industry IS NOT NULL AND industry!=''"
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def profile_stats() -> dict:
    """档案库统计（运维/日志用）。"""
    c = _conn()
    total = c.execute("SELECT COUNT(*) FROM bond_profile").fetchone()[0]
    active = c.execute("SELECT COUNT(*) FROM bond_profile WHERE status='active'").fetchone()[0]
    ind = c.execute(
        "SELECT COUNT(*) FROM bond_profile WHERE industry IS NOT NULL AND industry!=''"
    ).fetchone()[0]
    return {"total": total, "active": active, "delisted": total - active, "with_industry": ind}


def set_industry(stock_code: str, industry: str):
    with _conn() as c:
        c.execute("UPDATE universe SET industry=? WHERE stock_code=?", (industry, stock_code))


@timed("db.merge_daily")
def merge_daily(asset: str, code: str, df: pd.DataFrame):
    if df.empty:
        return
    rows = [(asset, code, d.strftime("%Y-%m-%d"), float(r["open"]), float(r["high"]),
             float(r["low"]), float(r["close"]), float(r["volume"]))
            for _, r in df.iterrows() for d in [pd.Timestamp(r["date"])]]
    with _conn() as c:
        c.executemany("INSERT OR REPLACE INTO daily_bar VALUES (?,?,?,?,?,?,?,?)", rows)


@timed("db.load_daily")
def load_daily(asset: str, code: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT date,open,close,high,low,volume FROM daily_bar WHERE asset=? AND code=? ORDER BY date",
        _conn(), params=(asset, code))
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    return df




@timed("db.load_minute_page")
def load_minute_page(asset: str, code: str, period: str, before: str | None = None,
                     limit: int = 501, inclusive: bool = False) -> pd.DataFrame:
    """按复合主键索引倒序 keyset 读取分钟线窗口，不扫描/物化全历史。

    返回按时间正序排列的数据；limit 建议传 page_size + 1，用多出的一根判断 has_more。
    before 为本地交易所时间字符串，inclusive=True 仅用于重采样基础周期边界。
    """
    limit = max(1, min(int(limit), 5000))
    clauses = ["asset=?", "code=?", "period=?"]
    params: list = [str(asset), str(code), str(period)]
    if before:
        clauses.append("dt<=?" if inclusive else "dt<?")
        params.append(str(before))
    params.append(limit)
    sql = (
        "SELECT dt,open,high,low,close,volume,volume_source,volume_unit,"
        "volume_mode,volume_period FROM minute_bar WHERE "
        + " AND ".join(clauses) + " ORDER BY dt DESC LIMIT ?"
    )
    df = pd.read_sql_query(sql, _conn(), params=tuple(params))
    if df.empty:
        return df
    df = df.iloc[::-1].reset_index(drop=True).rename(columns={"dt": "datetime"})
    df["datetime"] = pd.to_datetime(df["datetime"])
    df["date"] = df["datetime"].dt.normalize()
    return df


@timed("db.load_daily_page")
def load_daily_page(asset: str, code: str, before: str | None = None,
                    limit: int = 501, inclusive: bool = False) -> pd.DataFrame:
    """按 (asset,code,date) 主键倒序 keyset 读取日线窗口。"""
    limit = max(1, min(int(limit), 5000))
    clauses = ["asset=?", "code=?"]
    params: list = [str(asset), str(code)]
    if before:
        clauses.append("date<=?" if inclusive else "date<?")
        params.append(str(before)[:10])
    params.append(limit)
    sql = (
        "SELECT date,open,high,low,close,volume FROM daily_bar WHERE "
        + " AND ".join(clauses) + " ORDER BY date DESC LIMIT ?"
    )
    df = pd.read_sql_query(sql, _conn(), params=tuple(params))
    if df.empty:
        return df
    df = df.iloc[::-1].reset_index(drop=True)
    df["date"] = pd.to_datetime(df["date"])
    return df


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
    """合并分钟线；成交量来源/单位/累计属性必须显式提供，否则标记 unknown。"""
    if df.empty:
        return
    meta = volume_metadata or {}
    source = meta.get("source")
    unit = meta.get("unit")
    mode = meta.get("mode")
    metadata_period = meta.get("period")
    rows = [(asset, code, period, t.strftime("%Y-%m-%d %H:%M:%S"), float(r["open"]),
             float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"]),
             source, unit, mode, metadata_period)
            for _, r in df.iterrows() for t in [pd.Timestamp(r["datetime"])]]
    with _conn() as c:
        c.executemany(
            """INSERT OR REPLACE INTO minute_bar
               (asset,code,period,dt,open,high,low,close,volume,
                volume_source,volume_unit,volume_mode,volume_period)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)


@timed("db.load_minute")
def load_minute(asset: str, code: str, period: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT dt,open,close,high,low,volume,volume_source,volume_unit,volume_mode,volume_period FROM minute_bar WHERE asset=? AND code=? AND period=? ORDER BY dt",
        _conn(), params=(asset, code, period))
    if df.empty:
        return df
    df = df.rename(columns={"dt": "datetime"})
    df["datetime"] = pd.to_datetime(df["datetime"])
    df["date"] = df["datetime"].dt.normalize()
    return df


def save_snapshot(name: str, df: pd.DataFrame):
    """把一次成功抓取的全量结果落库（审计 B5/B9）：盘外直接读它，不走网络；
    updated_at 同时作为接口 as_of 的来源，让前端能区分实时与陈旧数据。"""
    if df is None or df.empty:
        return
    payload = df.to_json(orient="split", date_format="iso", double_precision=10)
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO snapshot VALUES (?,?,?)",
                  (name, payload, datetime.now().isoformat(timespec="seconds")))


def load_snapshot(name: str) -> tuple[pd.DataFrame, str | None]:
    """读最近一次落库的全量结果，返回 (DataFrame, updated_at)；无沉淀返回 (空表, None)。"""
    row = _conn().execute("SELECT payload, updated_at FROM snapshot WHERE name=?", (name,)).fetchone()
    if not row:
        return pd.DataFrame(), None
    try:
        return pd.read_json(io.StringIO(row[0]), orient="split", convert_dates=False), row[1]
    except ValueError as exc:
        log.warning("快照 %s 解析失败，按无沉淀处理：%s", name, exc)
        return pd.DataFrame(), None


def snapshot_age(name: str) -> float | None:
    """快照年龄（秒，审计 B9）；无沉淀返回 None。"""
    row = _conn().execute("SELECT updated_at FROM snapshot WHERE name=?", (name,)).fetchone()
    if not row:
        return None
    return round((datetime.now() - datetime.fromisoformat(row[0])).total_seconds(), 1)



def save_selection_snapshot(snapshot_date: str, profile: str, capture_phase: str,
                            captured_at: str, source_as_of: str | None,
                            macro: dict, weights: dict, rows: list) -> bool:
    """保存选券历史快照；同日/模式/阶段只保留首次观测，避免刷新覆盖历史。"""
    if capture_phase not in ("intraday", "post_close"):
        raise ValueError("选券快照阶段仅支持 intraday/post_close")
    if not rows:
        return False
    values = (
        snapshot_date, profile, capture_phase, captured_at, source_as_of,
        json.dumps(macro or {}, ensure_ascii=False, default=str, allow_nan=False),
        json.dumps(weights or {}, ensure_ascii=False, default=str, allow_nan=False),
        json.dumps(rows, ensure_ascii=False, default=str, allow_nan=False),
    )
    with _conn() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO selection_snapshot
               (snapshot_date,profile,capture_phase,captured_at,source_as_of,
                macro_json,weights_json,rows_json)
               VALUES (?,?,?,?,?,?,?,?)""", values)
        return cur.rowcount == 1


def list_selection_snapshots(start_date: str | None = None,
                             end_date: str | None = None,
                             profile: str | None = None,
                             limit: int = 100) -> list[dict]:
    """按时间倒序读取选券历史快照；不触发行情抓取。"""
    limit = max(1, min(int(limit), 500))
    clauses, params = [], []
    if start_date:
        clauses.append("snapshot_date >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("snapshot_date <= ?")
        params.append(end_date)
    if profile:
        clauses.append("profile = ?")
        params.append(profile)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = _conn().execute(
        """SELECT snapshot_date,profile,capture_phase,captured_at,source_as_of,
                  macro_json,weights_json,rows_json
           FROM selection_snapshot""" + where +
        " ORDER BY captured_at DESC LIMIT ?", (*params, limit)).fetchall()
    return [{
        "snapshot_date": row[0], "profile": row[1],
        "capture_phase": row[2], "captured_at": row[3],
        "source_as_of": row[4], "macro": json.loads(row[5]),
        "weights": json.loads(row[6]), "rows": json.loads(row[7]),
    } for row in rows]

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


@timed("db.append_market_tick")
def append_market_tick(comp: pd.DataFrame) -> int:
    """把一轮全市场比价快照按当前时间戳追加落库（追加模式，不覆盖历史）。

    参数:
        comp: fetch_comparison 的结果（东财比价表，全市场转债 + 正股行情）。
    返回:
        实际落库行数。
    """
    if comp is None or comp.empty:
        return 0
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cols = ["code", "name", "price", "chg_pct", "open", "high", "low", "volume",
            "amount", "premium", "convert_value", "convert_price",
            "stock_code", "stock_price", "stock_chg", "trading_status", "market_phase",
            "best_bid", "best_ask"]
    rows = []
    for _, r in comp.iterrows():
        vals = []
        for col in cols:
            v = r.get(col)
            if col in ("code", "name", "stock_code", "trading_status", "market_phase"):
                vals.append(None if pd.isna(v) else str(v))
            else:
                vals.append(None if pd.isna(v) else float(v))
        code = (vals[0] or "").strip()
        if not code:
            continue
        vals[0] = code.zfill(6)      # code 统一 6 位（与全市场表口径一致）
        rows.append([ts] + vals)
    with _conn() as c:
        c.executemany(
            "INSERT OR REPLACE INTO market_tick(ts,code,name,price,chg_pct,open,high,low,"
            "volume,amount,premium,convert_value,convert_price,stock_code,stock_price,stock_chg,"
            "trading_status,market_phase,best_bid,best_ask) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


@timed("db.load_market_ticks")
def load_market_ticks(code: str, start: str = "", end: str = "",
                      limit: int = 10000) -> pd.DataFrame:
    """读某只转债的 tick 历史（时间升序）。start/end 为 'YYYY-MM-DD HH:MM:SS' 前缀匹配。

    供后续研究/复盘用：根据时间戳区间取数，不做全表扫描（idx_tick_code_ts 命中）。
    """
    sql = "SELECT ts,price,chg_pct,volume,amount,premium,convert_value,stock_chg " \
          "FROM market_tick WHERE code=?"
    args: list = [str(code).zfill(6)]
    if start:
        sql += " AND ts>=?"
        args.append(start)
    if end:
        sql += " AND ts<=?"
        args.append(end)
    sql += " ORDER BY ts LIMIT ?"
    args.append(max(1, int(limit)))
    return pd.read_sql_query(sql, _conn(), params=args)


# 分钟 K 分周期保留窗口（交易日，用户 2026-11-20 定）：
# 1 分钟找炒作风格 5 天足够；5/15/30 分钟操作与回测 30 天；60 分钟看趋势 120 天；
# 日线全量（daily_bar 不参与清理）。
MINUTE_RETAIN_DAYS = {"1": 5, "5": 30, "15": 30, "30": 30, "60": 120}


def prune_minute_bars() -> dict:
    """按周期保留窗口清理 minute_bar（保留最近 N 个有数据的交易日）。

    cutoff 取「该周期现有数据的 distinct 日期降序第 N 个」——只依赖交易日历
    有数据的日期，节假日自动跳过；DELETE 幂等可重复执行。返回各周期删除行数。
    """
    out = {}
    with _conn() as c:
        periods = [r[0] for r in c.execute(
            "SELECT DISTINCT period FROM minute_bar").fetchall()]
        for period in periods:
            keep = MINUTE_RETAIN_DAYS.get(period)
            if keep is None:
                continue   # 未定义保留策略的周期不动（保守）
            row = c.execute(
                "SELECT substr(dt,1,10) FROM minute_bar WHERE period=? "
                "GROUP BY substr(dt,1,10) ORDER BY 1 DESC LIMIT 1 OFFSET ?",
                (period, keep - 1)).fetchone()
            if row is None:
                out[period] = 0   # 数据不足保留窗口，无需清理
                continue
            cur = c.execute("DELETE FROM minute_bar WHERE period=? AND substr(dt,1,10) < ?",
                            (period, row[0]))
            out[period] = cur.rowcount
    return out


def prune_market_tick(keep_days: int = TICK_RETAIN_DAYS) -> int:
    """清理保留期之外的 tick（默认仅删 100 天前的数据——「最少保留 100 天」的上界动作）。

    每天最多调用一次（同步线程的非交易时段分支负责调度）。
    返回删除行数。
    """
    cutoff = (datetime.now() - timedelta(days=int(keep_days))).strftime("%Y-%m-%d %H:%M:%S")
    with _conn() as c:
        cur = c.execute("DELETE FROM market_tick WHERE ts < ?", (cutoff,))
        return cur.rowcount


def save_fusion_strategy(strategy_id: str, name: str, description: str,
                         config: dict, execution: dict) -> dict:
    """以不可变版本方式保存融合策略定义，返回新版本号。"""
    import json as _json
    now = datetime.now().isoformat(timespec="seconds")
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM fusion_strategy_version WHERE strategy_id=?",
            (strategy_id,),
        ).fetchone()
        version = int(row[0]) + 1
        conn.execute(
            """INSERT INTO fusion_strategy_version
               (strategy_id,version,name,description,config_json,execution_json,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (strategy_id, version, name.strip(), description.strip(),
             _json.dumps(config, ensure_ascii=False, allow_nan=False),
             _json.dumps(execution, ensure_ascii=False, allow_nan=False), now),
        )
    return {"strategy_id": strategy_id, "version": version, "name": name.strip(),
            "description": description.strip(), "created_at": now}


def list_fusion_strategies(limit: int = 100) -> list[dict]:
    """每个策略只返回最新版本，按最近更新时间倒序。"""
    import json as _json
    rows = _conn().execute(
        """SELECT v.strategy_id,v.version,v.name,v.description,v.config_json,
                  v.execution_json,v.created_at
           FROM fusion_strategy_version v
           JOIN (SELECT strategy_id,MAX(version) AS version
                 FROM fusion_strategy_version GROUP BY strategy_id) latest
             ON latest.strategy_id=v.strategy_id AND latest.version=v.version
           ORDER BY v.created_at DESC LIMIT ?""",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    result = []
    for row in rows:
        try:
            result.append({
                "strategy_id": row[0], "version": row[1], "name": row[2],
                "description": row[3], "config": _json.loads(row[4]),
                "execution": _json.loads(row[5]), "updated_at": row[6],
            })
        except (TypeError, ValueError):
            log.warning("融合策略定义JSON损坏 strategy_id=%s version=%s", row[0], row[1])
    return result


def list_fusion_strategy_versions(limit: int = 500) -> list[dict]:
    """列出策略的全部不可变版本，供历史回归明确选择历史版本。"""
    import json as _json
    rows = _conn().execute(
        """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
           FROM fusion_strategy_version ORDER BY created_at DESC,strategy_id,version DESC
           LIMIT ?""",
        (max(1, min(int(limit), 2000)),),
    ).fetchall()
    result = []
    for row in rows:
        try:
            result.append({
                "strategy_id": row[0], "version": row[1], "name": row[2],
                "description": row[3], "config": _json.loads(row[4]),
                "execution": _json.loads(row[5]), "updated_at": row[6],
            })
        except (TypeError, ValueError):
            log.warning("融合策略版本JSON损坏 strategy_id=%s version=%s", row[0], row[1])
    return result


def get_fusion_strategy(strategy_id: str, version: int | None = None) -> dict | None:
    """读取指定版本；version为空时读取最新版本。"""
    import json as _json
    if version is None:
        row = _conn().execute(
            """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
               FROM fusion_strategy_version WHERE strategy_id=?
               ORDER BY version DESC LIMIT 1""", (strategy_id,),
        ).fetchone()
    else:
        row = _conn().execute(
            """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
               FROM fusion_strategy_version WHERE strategy_id=? AND version=?""",
            (strategy_id, int(version)),
        ).fetchone()
    if not row:
        return None
    try:
        return {"strategy_id": row[0], "version": row[1], "name": row[2],
                "description": row[3], "config": _json.loads(row[4]),
                "execution": _json.loads(row[5]), "created_at": row[6]}
    except (TypeError, ValueError):
        raise ValueError("保存的融合策略配置JSON损坏")


def save_sync_state(name: str, state: dict):
    """同步线程状态落库（单行 JSON，读方毫秒级）。"""
    import json as _json
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?,?)",
                  (name, _json.dumps(state, ensure_ascii=False),
                   datetime.now().isoformat(timespec="seconds")))


def load_sync_state(name: str) -> dict | None:
    import json as _json
    row = _conn().execute("SELECT state FROM sync_state WHERE name=?", (name,)).fetchone()
    if not row:
        return None
    try:
        return _json.loads(row[0])
    except ValueError:
        return None


@timed("db.market_tick_health")
def market_tick_health() -> dict:
    """直接核对 market_tick 实际落库新鲜度；不以线程状态代替数据状态。"""
    conn = _conn()
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_tick'"
    ).fetchone()
    if not exists:
        return {"available": False, "reason": "market_tick table does not exist"}
    latest_ts = conn.execute("SELECT MAX(ts) FROM market_tick").fetchone()[0]
    hour = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT code) FROM market_tick "
        "WHERE ts >= datetime('now','localtime','-1 hour')"
    ).fetchone()
    latest_rows = latest_codes = 0
    age_seconds = None
    if latest_ts:
        latest_rows, latest_codes = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT code) FROM market_tick WHERE ts=?",
            (latest_ts,),
        ).fetchone()
        try:
            age_seconds = round(
                (datetime.now() - datetime.fromisoformat(latest_ts)).total_seconds(), 1
            )
        except ValueError:
            pass
    return {
        "available": True,
        "latest_ts": latest_ts,
        "latest_age_seconds": age_seconds,
        "latest_snapshot_rows": latest_rows,
        "latest_snapshot_codes": latest_codes,
        "last_hour_rows": hour[0],
        "last_hour_codes": hour[1],
    }


def tick_status() -> dict:
    """tick 同步状态（/api/overview 的 store 字段展示；读 sync_state 单行，不打大表）。"""
    st = load_sync_state("market_tick") or {}
    return {"tick_last_ts": st.get("last_ts"),
            "tick_last_rows": st.get("last_rows", 0),
            "tick_total_rows": st.get("total_rows", 0),
            "tick_retain_days": TICK_RETAIN_DAYS}



def bond_daily_coverage_range(start_date: str, end_date: str,
                              status: str = "active",
                              codes: list[str] | None = None) -> dict:
    """按真实交易日历检查指定回测区间逐日覆盖；只读本地 daily_bar。"""
    from datetime import date as _date, timedelta as _timedelta
    import re

    status = (status or "active").strip().lower()
    if status not in ("active", "delisted", "all"):
        raise ValueError("标的状态仅支持 active、delisted、all")
    try:
        start = _date.fromisoformat(str(start_date))
        end = _date.fromisoformat(str(end_date))
    except (TypeError, ValueError):
        raise ValueError("回测区间必须使用 YYYY-MM-DD 日期")
    if end < start:
        raise ValueError("回测结束日期不能早于开始日期")
    if (end - start).days > 3653:
        raise ValueError("单次覆盖检查区间不能超过 10 年")

    requested = []
    for code in (codes or []):
        value = str(code).strip()
        if not re.fullmatch(r"\d{6}", value):
            raise ValueError(f"非法转债代码：{value}")
        if value not in requested:
            requested.append(value)
    if len(requested) > 1000:
        raise ValueError("单次最多检查 1000 只转债")

    status_clause = "" if status == "all" else "WHERE status = ?"
    params = () if status == "all" else (status,)
    universe_sql = """
      WITH bond_rows AS (
        SELECT p.code,p.name,p.status FROM bond_profile p
        UNION ALL
        SELECT u.code,u.name,'active' FROM universe u
         LEFT JOIN bond_profile p ON p.code=u.code WHERE p.code IS NULL
      )
      SELECT code,name,status FROM bond_rows
    """
    eligible = _conn().execute(universe_sql + " " + status_clause, params).fetchall()
    eligible_map = {str(row[0]): {"code": str(row[0]), "name": row[1], "status": row[2]}
                    for row in eligible}
    unknown = [code for code in requested if code not in eligible_map]
    selected = requested if requested else sorted(eligible_map)
    selected = [code for code in selected if code in eligible_map]
    if len(selected) > 1000:
        raise ValueError("当前标的池超过 1000 只，请先缩小范围")

    trading_days = []
    cursor = start
    while cursor <= end:
        if is_trading_day(cursor):
            trading_days.append(cursor.isoformat())
        cursor += _timedelta(days=1)
    if not trading_days:
        raise ValueError("所选区间没有可检查的交易日")

    actual = {}
    selected_set = set(selected)
    # 分批查询，避免 SQLite 参数上限，也避免扫描/装载区间内全部债券日线。
    for offset in range(0, len(selected), 500):
        chunk = selected[offset:offset + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = _conn().execute(
            f"SELECT code,date FROM daily_bar WHERE asset='bond' AND date>=? AND date<=? "
            f"AND code IN ({placeholders})",
            (start.isoformat(), end.isoformat(), *chunk),
        ).fetchall()
        for code, day in rows:
            actual.setdefault(str(code), set()).add(str(day))

    items = []
    expected_per_code = len(trading_days)
    expected_set = set(trading_days)
    for code in selected:
        days = actual.get(code, set()) & expected_set
        missing_days = [day for day in trading_days if day not in days]
        meta = eligible_map[code]
        items.append({
            **meta, "expected_bars": expected_per_code,
            "actual_bars": len(days),
            "missing_bars": len(missing_days),
            "first_bar_date": min(days) if days else None,
            "last_bar_date": max(days) if days else None,
            "complete": not missing_days,
            "missing_dates": missing_days[:30],
        })
    expected = len(selected) * expected_per_code
    actual_count = sum(item["actual_bars"] for item in items)
    missing_count = expected - actual_count
    return {
        "status": status, "start_date": start.isoformat(), "end_date": end.isoformat(),
        "calendar_loaded": is_calendar_loaded(),
        "calendar_note": None if is_calendar_loaded() else "交易所日历未加载，当前按周末过滤工作日；节假日/调休口径可能不完整",
        "trading_days": len(trading_days), "total": len(selected),
        "expected_bars": expected, "actual_bars": actual_count,
        "missing_bars": max(0, missing_count),
        "coverage_pct": round(actual_count / expected * 100, 2) if expected else 0.0,
        "complete_codes": sum(1 for item in items if item["complete"]),
        "incomplete_codes": sum(1 for item in items if not item["complete"]),
        "unknown_codes": unknown, "items": items,
    }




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


def save_backtest_universe_pool(name: str, codes: list[str],
                                pool_id: str | None = None) -> dict:
    """保存静态回测标的池，并在保存日记录不可变成员快照。"""
    import re
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("标的池名称不能为空且不能超过80个字符")
    clean = []
    for raw in codes or []:
        code = str(raw).strip()
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError(f"非法转债代码：{code}")
        if code not in clean:
            clean.append(code)
    if not 1 <= len(clean) <= 1000:
        raise ValueError("静态标的池需包含1~1000只转债")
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
                   VALUES(?,?,'static',?,'{}',?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                     codes_json=excluded.codes_json,updated_at=excluded.updated_at""",
                (pool_id, name, json.dumps(clean, ensure_ascii=False), created_at, now),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("标的池名称已存在，请更换名称") from exc
        conn.execute(
            """INSERT OR REPLACE INTO backtest_universe_pool_snapshot
               (pool_id,snapshot_date,captured_at,codes_json,source)
               VALUES(?,?,?,?,?)""",
            (pool_id, date.today().isoformat(), now,
             json.dumps(clean, ensure_ascii=False), "pool_saved"),
        )
    return get_backtest_universe_pool(pool_id)


def list_backtest_universe_pools() -> list[dict]:
    rows = _conn().execute(
        "SELECT id,name,pool_type,codes_json,created_at,updated_at "
        "FROM backtest_universe_pool ORDER BY updated_at DESC,name"
    ).fetchall()
    result = []
    for pool_id, name, pool_type, codes_json, created_at, updated_at in rows:
        try:
            count = len(json.loads(codes_json))
        except (TypeError, ValueError):
            count = 0
        if pool_type == "dynamic":
            latest = _conn().execute(
                "SELECT codes_json FROM backtest_universe_pool_snapshot "
                "WHERE pool_id=? ORDER BY snapshot_date DESC LIMIT 1", (pool_id,)
            ).fetchone()
            try:
                count = len(json.loads(latest[0])) if latest else 0
            except (TypeError, ValueError):
                count = 0
        result.append({"id": pool_id, "name": name, "pool_type": pool_type,
                       "count": count, "created_at": created_at, "updated_at": updated_at})
    return result


def get_backtest_universe_pool(pool_id: str,
                               as_of_date: str | None = None) -> dict | None:
    row = _conn().execute(
        "SELECT id,name,pool_type,codes_json,filters_json,created_at,updated_at "
        "FROM backtest_universe_pool WHERE id=?", (pool_id,)
    ).fetchone()
    if not row:
        return None
    if as_of_date:
        try:
            _date = date.fromisoformat(as_of_date)
        except ValueError as exc:
            raise ValueError("历史快照日期必须使用 YYYY-MM-DD") from exc
        # 动态池必须有该日的精确收盘快照；不能把上一交易日成员沿用到缺失日期。
        # 静态池则按最后一次保存且不晚于查询日期的成员快照读取。
        date_operator = "=" if row[2] == "dynamic" else "<="
        snap = _conn().execute(
            f"""SELECT snapshot_date,captured_at,codes_json,source,filters_json,metrics_json
                FROM backtest_universe_pool_snapshot
                WHERE pool_id=? AND snapshot_date {date_operator} ?
                ORDER BY snapshot_date DESC LIMIT 1""",
            (pool_id, _date.isoformat()),
        ).fetchone()
        if not snap:
            return {"id": row[0], "name": row[1], "pool_type": row[2],
                    "codes": [], "as_of_date": _date.isoformat(),
                    "snapshot_available": False, "snapshot_date": None}
        return {"id": row[0], "name": row[1], "pool_type": row[2],
                "codes": json.loads(snap[2]), "as_of_date": _date.isoformat(),
                "snapshot_available": True, "snapshot_date": snap[0],
                "captured_at": snap[1], "snapshot_source": snap[3],
                "filters": json.loads(snap[4] or "{}"),
                "metrics": json.loads(snap[5] or "{}")}
    return {"id": row[0], "name": row[1], "pool_type": row[2],
            "codes": json.loads(row[3]), "filters": json.loads(row[4]),
            "created_at": row[5], "updated_at": row[6],
            "snapshot_available": True}



def list_backtest_universe_pool_snapshots(pool_id: str, start_date: str,
                                          end_date: str) -> list[dict]:
    """读取指定区间内真实落库的每日成员快照，不向前填充缺失日期。"""
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("快照区间必须使用 YYYY-MM-DD") from exc
    if end < start:
        raise ValueError("快照结束日期不能早于开始日期")
    rows = _conn().execute(
        """SELECT snapshot_date,captured_at,codes_json,source,filters_json,metrics_json
           FROM backtest_universe_pool_snapshot
           WHERE pool_id=? AND snapshot_date>=? AND snapshot_date<=?
           ORDER BY snapshot_date""",
        (pool_id, start.isoformat(), end.isoformat()),
    ).fetchall()
    return [{
        "snapshot_date": row[0], "captured_at": row[1],
        "codes": json.loads(row[2]), "source": row[3],
        "filters": json.loads(row[4] or "{}"),
        "metrics": json.loads(row[5] or "{}"),
    } for row in rows]


def list_bond_daily_trading_dates(start_date: str, end_date: str) -> list[str]:
    """从本地可转债日线沉淀中读取真实存在的交易日期。"""
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("交易日期区间必须使用 YYYY-MM-DD") from exc
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    return [row[0] for row in _conn().execute(
        """SELECT DISTINCT date FROM daily_bar
           WHERE asset='bond' AND date>=? AND date<=? ORDER BY date""",
        (start.isoformat(), end.isoformat()),
    ).fetchall()]


def delete_backtest_universe_pool(pool_id: str) -> bool:
    with _conn() as conn:
        conn.execute("DELETE FROM backtest_universe_pool_snapshot WHERE pool_id=?", (pool_id,))
        cursor = conn.execute("DELETE FROM backtest_universe_pool WHERE id=?", (pool_id,))
    return cursor.rowcount > 0


def list_backtest_universe_codes(status: str = "active") -> dict:
    """返回回测标的池完整代码列表，供全选/批量回测使用。"""
    status = (status or "active").strip().lower()
    if status not in ("active", "delisted", "all"):
        raise ValueError("标的状态仅支持 active、delisted、all")
    status_clause = "" if status == "all" else "WHERE status = ?"
    params = () if status == "all" else (status,)
    sql = """
      WITH bond_rows AS (
        SELECT p.code,COALESCE(NULLIF(p.name,''),u.name) AS name,p.status
          FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
        UNION ALL
        SELECT u.code,u.name,'active' FROM universe u
          LEFT JOIN bond_profile p ON p.code=u.code WHERE p.code IS NULL
      )
      SELECT code,name,status FROM bond_rows
    """
    rows = _conn().execute(
        sql + " " + status_clause + " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END,code",
        params,
    ).fetchall()
    return {
        "status": status, "total": len(rows),
        "codes": [str(row[0]) for row in rows],
        "rows": [{"code": str(row[0]), "name": row[1], "status": row[2]} for row in rows],
    }


def search_bond_profiles(q: str = "", status: str = "active",
                         page: int = 1, page_size: int = 50) -> dict:
    """分页检索完整可转债档案；同时补入尚未进入档案同步表的当前 universe 标的。

    搜索范围覆盖转债代码/名称、正股代码/名称；不触发行情网络请求。
    status 支持 active、delisted、all。
    """
    q = (q or "").strip()
    status = (status or "active").strip().lower()
    if status not in ("active", "delisted", "all"):
        raise ValueError("标的状态仅支持 active、delisted、all")
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    clauses = []
    params: list = []
    if status != "all":
        clauses.append("status = ?")
        params.append(status)
    if q:
        clauses.append("(code LIKE ? OR name LIKE ? OR stock_code LIKE ? OR stock_name LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like, like])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    cte = """
      WITH bond_rows AS (
        SELECT p.code, COALESCE(NULLIF(p.name,''),u.name) AS name, p.status,
               p.listing_date, p.delist_date, p.expire_date, p.rating,
               p.issue_scale, p.coupon_ir, COALESCE(p.convert_price,u.convert_price) AS convert_price,
               COALESCE(NULLIF(p.stock_code,''),u.stock_code) AS stock_code,
               COALESCE(NULLIF(p.stock_name,''),u.stock_name) AS stock_name,
               COALESCE(NULLIF(p.industry,''),u.industry) AS industry
          FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
        UNION ALL
        SELECT u.code, u.name, 'active', NULL, NULL, NULL, NULL,
               NULL, NULL, u.convert_price, u.stock_code, u.stock_name, u.industry
          FROM universe u LEFT JOIN bond_profile p ON p.code=u.code
         WHERE p.code IS NULL
      )
    """
    conn = _conn()
    total = conn.execute(cte + "SELECT COUNT(*) FROM bond_rows" + where, params).fetchone()[0]
    rows = conn.execute(
        cte + "SELECT code,name,status,listing_date,delist_date,expire_date,rating,"
        "issue_scale,coupon_ir,convert_price,stock_code,stock_name,industry "
        "FROM bond_rows" + where +
        " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, "
        "COALESCE(listing_date,'') DESC, code LIMIT ? OFFSET ?",
        (*params, page_size, (page - 1) * page_size),
    ).fetchall()
    columns = ("code", "name", "status", "listing_date", "delist_date", "expire_date",
               "rating", "issue_scale", "coupon_ir", "convert_price",
               "stock_code", "stock_name", "industry")
    return {"rows": [row_to_dict(columns, row) for row in rows],
            "total": int(total), "page": page, "page_size": page_size}


def bond_daily_coverage(status: str = "active") -> dict:
    """统计回测标的池本地日线覆盖，不触发网络请求。

    last_bar_date 与最近已收盘交易日比较，仅代表末端新鲜度；
    bars/first_bar_date 用于判断历史样本深度，不能替代指定区间逐日完整性校验。
    """
    status = (status or "active").strip().lower()
    if status not in ("active", "delisted", "all"):
        raise ValueError("标的状态仅支持 active、delisted、all")
    status_clause = "" if status == "all" else "WHERE status = ?"
    params = () if status == "all" else (status,)
    sql = f"""
      WITH bond_rows AS (
        SELECT p.code, COALESCE(NULLIF(p.name,''),u.name) AS name, p.status
          FROM bond_profile p LEFT JOIN universe u ON u.code=p.code
        UNION ALL
        SELECT u.code, u.name, 'active'
          FROM universe u LEFT JOIN bond_profile p ON p.code=u.code
         WHERE p.code IS NULL
      ),
      coverage AS (
        SELECT code, COUNT(*) AS bars, MIN(date) AS first_bar_date, MAX(date) AS last_bar_date
          FROM daily_bar WHERE asset='bond' GROUP BY code
      )
      SELECT b.code,b.name,b.status,COALESCE(c.bars,0),c.first_bar_date,c.last_bar_date
        FROM bond_rows b LEFT JOIN coverage c ON c.code=b.code
        {status_clause}
       ORDER BY CASE b.status WHEN 'active' THEN 0 ELSE 1 END,b.code
    """
    rows = _conn().execute(sql, params).fetchall()
    as_of = last_trading_day().isoformat()
    items = []
    for code, name, bond_status, bars, first_date, last_date in rows:
        items.append({
            "code": code, "name": name, "status": bond_status,
            "bars": int(bars or 0), "first_bar_date": first_date,
            "last_bar_date": last_date,
            "has_data": bool(bars),
            "fresh": bool(last_date and str(last_date) >= as_of),
        })
    total = len(items)
    covered = sum(1 for item in items if item["has_data"])
    fresh = sum(1 for item in items if item["fresh"])
    return {
        "status": status, "as_of": as_of, "total": total,
        "covered": covered, "missing": total - covered,
        "fresh": fresh, "stale": covered - fresh,
        "coverage_pct": round(covered / total * 100, 2) if total else 0.0,
        "items": items,
    }
