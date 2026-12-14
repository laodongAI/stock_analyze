"""SQLite repository for append-only V1 market tick snapshots."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Callable

import pandas as pd


class SQLiteV1MarketTickRepository:
    """Persistence adapter for the existing V1 market_tick table."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def append_market_tick(self, comp: pd.DataFrame) -> int:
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
        with self._conn() as c:
            c.executemany(
                "INSERT OR REPLACE INTO market_tick(ts,code,name,price,chg_pct,open,high,low,"
                "volume,amount,premium,convert_value,convert_price,stock_code,stock_price,stock_chg,"
                "trading_status,market_phase,best_bid,best_ask) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def load_market_ticks(self, code: str, start: str = "", end: str = "",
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
        return pd.read_sql_query(sql, self._conn(), params=args)
    
    
    # 分钟 K 分周期保留窗口（交易日，用户 2026-11-20 定）：
    # 1 分钟找炒作风格 5 天足够；5/15/30 分钟操作与回测 30 天；60 分钟看趋势 120 天；
    # 日线全量（daily_bar 不参与清理）。
    MINUTE_RETAIN_DAYS = {"1": 5, "5": 30, "15": 30, "30": 30, "60": 120}

    def prune_market_tick(self, keep_days: int = TICK_RETAIN_DAYS) -> int:
        """清理保留期之外的 tick（默认仅删 100 天前的数据——「最少保留 100 天」的上界动作）。
    
        每天最多调用一次（同步线程的非交易时段分支负责调度）。
        返回删除行数。
        """
        cutoff = (datetime.now() - timedelta(days=int(keep_days))).strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            cur = c.execute("DELETE FROM market_tick WHERE ts < ?", (cutoff,))
            return cur.rowcount

    def market_tick_health(self, ) -> dict:
        """直接核对 market_tick 实际落库新鲜度；不以线程状态代替数据状态。"""
        conn = self._conn()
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


__all__ = ["SQLiteV1MarketTickRepository"]
