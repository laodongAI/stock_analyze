"""Thread-local connection and schema bootstrap for the legacy V1 store.db.

This adapter preserves the existing V1 database path, WAL, connection lifetime,
tuple row shape and additive migration behavior. It intentionally does not merge
or share a connection with the Strategy V2 database.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time

from infrastructure.persistence.sqlite import connect_sqlite
from infrastructure.persistence.sqlite import execute_schema_transaction

_local = threading.local()
_schema_migration_lock = threading.Lock()


def _apply_additive_migrations(conn: sqlite3.Connection) -> None:
    """Apply idempotent V1 compatibility columns inside the caller's transaction."""
    tick_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(market_tick)")
    }
    for column, column_type in (
        ("trading_status", "TEXT"), ("market_phase", "TEXT"),
        ("best_bid", "REAL"), ("best_ask", "REAL"),
    ):
        if column not in tick_columns:
            conn.execute(
                f"ALTER TABLE market_tick ADD COLUMN {column} {column_type}"
            )
            tick_columns.add(column)

    minute_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(minute_bar)")
    }
    for column in ("volume_source", "volume_unit", "volume_mode", "volume_period"):
        if column not in minute_columns:
            conn.execute(f"ALTER TABLE minute_bar ADD COLUMN {column} TEXT")
            minute_columns.add(column)

    snapshot_columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(backtest_universe_pool_snapshot)"
        )
    }
    for column in ("filters_json", "metrics_json"):
        if column not in snapshot_columns:
            conn.execute(
                "ALTER TABLE backtest_universe_pool_snapshot "
                f"ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'"
            )
            snapshot_columns.add(column)


def _enable_wal_mode(conn: sqlite3.Connection, *, timeout: float = 30.0) -> None:
    """Retry the WAL mode transition when another process is bootstrapping.

    SQLite's journal_mode PRAGMA can return SQLITE_BUSY immediately even when
    the connection has a busy timeout. Cold-starting multiple worker processes
    therefore needs an explicit bounded retry around this one-time transition.
    """
    deadline = time.monotonic() + timeout
    delay = 0.025
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if not any(token in message for token in ("locked", "busy")):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.5)


def _migrate_additive_schema(conn: sqlite3.Connection) -> None:
    """Serialize additive compatibility migrations across threads and processes."""
    with _schema_migration_lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _apply_additive_migrations(conn)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise


def get_connection(database_path: str) -> sqlite3.Connection:
    requested_path = os.path.abspath(os.fspath(database_path))
    conn = getattr(_local, "conn", None)
    cached_path = getattr(_local, "database_path", None)
    if conn is not None and cached_path != requested_path:
        conn.close()
        conn = None
    elif conn is not None:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            conn = None
    if conn is None:
        conn = connect_sqlite(requested_path, timeout=30, busy_timeout_ms=30000, row_factory=None)
        try:
            # 首次连接的 WAL 模式设置和基础建表也属于初始化临界区；
            # 仅锁 ALTER TABLE 不够，否则多个线程仍可能在 PRAGMA journal_mode 处相撞。
            with _schema_migration_lock:
                _enable_wal_mode(conn)
                execute_schema_transaction(conn, """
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
            -- Daily membership snapshots begin at deployment; no mutable-current backfill.
            CREATE TABLE IF NOT EXISTS universe_snapshot_history(
              snapshot_date TEXT PRIMARY KEY,
              snapshot_id TEXT NOT NULL UNIQUE,
              captured_at TEXT NOT NULL,
              member_count INTEGER NOT NULL,
              content_sha256 TEXT NOT NULL,
              schema_version INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS universe_member_snapshot(
              snapshot_date TEXT NOT NULL,
              code TEXT NOT NULL,
              name TEXT NOT NULL,
              stock_code TEXT NOT NULL,
              stock_name TEXT NOT NULL,
              industry TEXT,
              convert_price REAL,
              observed_at TEXT NOT NULL,
              PRIMARY KEY(snapshot_date, code),
              FOREIGN KEY(snapshot_date) REFERENCES universe_snapshot_history(snapshot_date));
            CREATE INDEX IF NOT EXISTS idx_universe_member_snapshot_code_date
              ON universe_member_snapshot(code, snapshot_date);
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
                """, migration=_apply_additive_migrations)
            # Base tables/indexes/triggers and additive compatibility columns now
            # commit or roll back as one DDL unit. BEGIN IMMEDIATE inside the
            # shared helper serializes competing processes; this lock also
            # avoids same-process PRAGMA journal_mode/bootstrap races.
    
        except BaseException:
            conn.close()
            raise
        _local.conn = conn
        _local.database_path = requested_path
    return conn


def checkpoint(database_path: str, logger: logging.Logger | None = None):
    """Checkpoint and truncate the V1 WAL using the canonical thread connection."""
    log = logger or logging.getLogger(__name__)
    try:
        row = get_connection(database_path).execute(
            "PRAGMA wal_checkpoint(TRUNCATE)"
        ).fetchone()
        log.debug("WAL checkpoint 完成：%s", row)
        return row
    except Exception as exc:
        log.warning("WAL checkpoint 失败：%s", exc)
        return None


__all__ = ["get_connection", "checkpoint"]
