# -*- coding: utf-8 -*-
"""策略集存储层（表前缀 rs_）：不可变版本、运行配置、模拟账本、回测/复盘/迭代记录。

与 fusion_live 的模拟账本完全隔离；本模块不涉及任何真实交易表。
全部JSON写入前把NaN/Infinity洗成None（浏览器严格JSON解析遇到NaN会整页失败）。
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime
from typing import Any

from stock_analysis import store
from domains.strategy.legacy_strategy_set import StrategySet

SCHEMA = """
CREATE TABLE IF NOT EXISTS rs_strategy_version(
  strategy_id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '', definition_json TEXT NOT NULL,
  parent_version INTEGER, origin TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
  change_summary_json TEXT NOT NULL DEFAULT '[]', attribution_json TEXT NOT NULL DEFAULT '{}',
  rules_digest TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(strategy_id, version));
CREATE TABLE IF NOT EXISTS rs_run_config(
  strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
  paper_enabled INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(strategy_id, version));
CREATE TABLE IF NOT EXISTS rs_event(
  event_id TEXT PRIMARY KEY, day TEXT NOT NULL, source TEXT NOT NULL,
  strategy_id TEXT NOT NULL, version INTEGER NOT NULL, code TEXT,
  event_type TEXT NOT NULL, side TEXT, stage TEXT, occurred_at TEXT NOT NULL,
  price REAL, quantity REAL, reason TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS idx_rs_event_lookup ON rs_event(source, strategy_id, version, day);
CREATE TABLE IF NOT EXISTS rs_trade(
  trade_id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy_id TEXT NOT NULL,
  version INTEGER NOT NULL, code TEXT NOT NULL, entry_at TEXT NOT NULL, exit_at TEXT NOT NULL,
  entry_price REAL NOT NULL, exit_price REAL NOT NULL, quantity INTEGER NOT NULL,
  pnl REAL NOT NULL, ret REAL NOT NULL, entry_fee REAL NOT NULL, exit_fee REAL NOT NULL,
  bars_held INTEGER NOT NULL, peak_close REAL, max_gain REAL,
  exit_reason TEXT NOT NULL, entry_reason TEXT NOT NULL,
  stages_json TEXT NOT NULL DEFAULT '[]', day TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_rs_trade_lookup ON rs_trade(source, strategy_id, version, day);
CREATE TABLE IF NOT EXISTS rs_fill(
  fill_id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy_id TEXT NOT NULL,
  version INTEGER NOT NULL, trade_id TEXT NOT NULL, code TEXT NOT NULL, side TEXT NOT NULL,
  stage TEXT NOT NULL, signal_at TEXT NOT NULL, bar_at TEXT NOT NULL, bar_end TEXT NOT NULL,
  price REAL NOT NULL, reference_price REAL NOT NULL, quantity INTEGER NOT NULL, fee REAL NOT NULL,
  reason TEXT NOT NULL DEFAULT '', detail_json TEXT NOT NULL DEFAULT '{}', day TEXT NOT NULL,
  UNIQUE(source, strategy_id, version, code, side, signal_at, bar_end));
CREATE INDEX IF NOT EXISTS idx_rs_fill_lookup ON rs_fill(source, strategy_id, version, day);
CREATE TABLE IF NOT EXISTS rs_position(
  position_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
  code TEXT NOT NULL, trade_id TEXT NOT NULL, quantity INTEGER NOT NULL, amount REAL NOT NULL,
  entry_fee REAL NOT NULL, first_fill_at TEXT, signal_at TEXT,
  stage_index INTEGER NOT NULL DEFAULT 0, peak_close REAL, bars_held INTEGER NOT NULL DEFAULT 0,
  rounds INTEGER NOT NULL DEFAULT 1, entry_reasons_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'open', opened_day TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_rs_position_open ON rs_position(strategy_id, version, status);
CREATE TABLE IF NOT EXISTS rs_order(
  order_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
  code TEXT NOT NULL, side TEXT NOT NULL, stage TEXT NOT NULL, quantity INTEGER NOT NULL,
  filled INTEGER NOT NULL DEFAULT 0, signal_at TEXT NOT NULL, expires_at TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', detail_json TEXT NOT NULL DEFAULT '{}',
  trade_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_rs_order_pending ON rs_order(strategy_id, version, status);
CREATE TABLE IF NOT EXISTS rs_account(
  strategy_id TEXT NOT NULL, version INTEGER NOT NULL, source TEXT NOT NULL,
  cash REAL NOT NULL, initial_cash REAL NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY(strategy_id, version, source));
CREATE TABLE IF NOT EXISTS rs_backtest(
  run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, bar_minutes INTEGER NOT NULL,
  window_start TEXT, window_end TEXT, days INTEGER, universe INTEGER,
  results_json TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS rs_review(
  day TEXT NOT NULL, strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
  generated_at TEXT NOT NULL, review_json TEXT NOT NULL,
  PRIMARY KEY(day, strategy_id, version));
CREATE TABLE IF NOT EXISTS rs_iteration(
  iteration_id TEXT PRIMARY KEY, day TEXT NOT NULL, strategy_id TEXT NOT NULL,
  from_version INTEGER NOT NULL, to_version INTEGER, created_at TEXT NOT NULL,
  attribution_json TEXT NOT NULL, candidates_json TEXT NOT NULL,
  guards_json TEXT NOT NULL, decision TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
"""

_VERSION_COLUMNS = ("strategy_id", "version", "name", "description", "parent_version", "origin",
                    "actor", "reason", "rules_digest", "created_at")


def _db():
    conn = store.connect()
    conn.executescript(SCHEMA)
    return conn


def ensure_schema() -> None:
    _db()


def _clean(value: Any) -> Any:
    """NaN/Infinity -> None；numpy 标量 -> Python 标量；Timestamp -> 字符串。"""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v) for v in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return _clean(value.item())
        except (ValueError, AttributeError):
            return str(value)
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return value


def _json(value: Any) -> str:
    return json.dumps(_clean(value), ensure_ascii=False, allow_nan=False, default=str)


clean_json = _clean


def _loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def event_id(source: str, strategy_id: str, version: int, code: str | None, event_type: str,
             occurred_at: str, side: str | None = None, stage: str | None = None) -> str:
    key = f"{source}|{strategy_id}|{version}|{code}|{event_type}|{occurred_at}|{side}|{stage}"
    return uuid.uuid5(uuid.NAMESPACE_URL, "rs-event:" + key).hex


# ---------------- 版本 ----------------
def save_version(strategy_set, *, actor: str, reason: str, change_summary: list | None = None,
                 parent_version: int | None = None, origin: str = "evolution",
                 attribution: dict | None = None) -> dict:
    """追加一个不可变版本；版本号在写锁内单调递增。"""
    if not isinstance(strategy_set, StrategySet):
        raise TypeError("save_version 需要 StrategySet")
    strategy_set.rules.validate()
    definition = strategy_set.to_definition()
    now = _now()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT COALESCE(MAX(version),0), COUNT(*) FROM rs_strategy_version "
                           "WHERE strategy_id=?", (strategy_set.strategy_id,)).fetchone()
        version = int(row[0]) + 1
        parent = parent_version if parent_version is not None else (int(row[0]) or None)
        conn.execute(
            """INSERT INTO rs_strategy_version
               (strategy_id,version,name,description,definition_json,parent_version,origin,actor,
                reason,change_summary_json,attribution_json,rules_digest,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (strategy_set.strategy_id, version, strategy_set.name, strategy_set.description,
             _json(definition), parent, origin, actor, reason, _json(change_summary or []),
             _json(attribution or {}), strategy_set.digest(), now))
    return {"strategy_id": strategy_set.strategy_id, "version": version, "name": strategy_set.name,
            "parent_version": parent, "origin": origin, "created_at": now}


def _row_to_version(row) -> dict | None:
    if row is None:
        return None
    out = dict(zip(_VERSION_COLUMNS, row[:len(_VERSION_COLUMNS)], strict=False))
    out["definition"] = _loads(row[len(_VERSION_COLUMNS)], {})
    out["change_summary"] = _loads(row[len(_VERSION_COLUMNS) + 1], [])
    out["attribution"] = _loads(row[len(_VERSION_COLUMNS) + 2], {})
    return out


_SELECT_VERSION = ("SELECT strategy_id,version,name,description,parent_version,origin,actor,reason,"
                   "rules_digest,created_at,definition_json,change_summary_json,attribution_json "
                   "FROM rs_strategy_version")


def get_version(strategy_id: str, version: int | None = None) -> dict | None:
    if version is None:
        row = _db().execute(_SELECT_VERSION + " WHERE strategy_id=? ORDER BY version DESC LIMIT 1",
                            (strategy_id,)).fetchone()
    else:
        row = _db().execute(_SELECT_VERSION + " WHERE strategy_id=? AND version=?",
                            (strategy_id, int(version))).fetchone()
    return _row_to_version(row)


def list_versions(strategy_id: str | None = None, limit: int = 500) -> list[dict]:
    sql, args = _SELECT_VERSION, []
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args.append(strategy_id)
    sql += " ORDER BY strategy_id, version"
    rows = _db().execute(sql, args).fetchall()
    return [v for v in (_row_to_version(r) for r in rows) if v]


def load_strategy_set(strategy_id: str, version: int | None = None):
    """读取版本并还原成 StrategySet；版本不存在返回 None。"""
    record = get_version(strategy_id, version)
    if not record:
        return None
    return StrategySet.from_definition(record["definition"])


# ---------------- 运行配置 ----------------
def ensure_run_config(strategy_id: str, version: int) -> None:
    with _db() as conn:
        conn.execute("INSERT OR IGNORE INTO rs_run_config"
                     "(strategy_id,version,paper_enabled,is_active,updated_at,updated_by)"
                     " VALUES (?,?,0,0,?,'')", (strategy_id, int(version), _now()))


def get_run_config(strategy_id: str, version: int) -> dict:
    row = _db().execute("SELECT strategy_id,version,paper_enabled,is_active,updated_at,updated_by "
                        "FROM rs_run_config WHERE strategy_id=? AND version=?",
                        (strategy_id, int(version))).fetchone()
    if not row:
        return {"strategy_id": strategy_id, "version": int(version), "paper_enabled": False,
                "is_active": False, "updated_at": None, "updated_by": ""}
    return {"strategy_id": row[0], "version": int(row[1]), "paper_enabled": bool(row[2]),
            "is_active": bool(row[3]), "updated_at": row[4], "updated_by": row[5]}


def set_run_config(strategy_id: str, version: int, *, paper_enabled: bool | None = None,
                   is_active: bool | None = None, updated_by: str = "") -> dict:
    """更新运行配置；设为主力时同一策略集的其它版本自动失去主力标记。"""
    ensure_run_config(strategy_id, int(version))
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if is_active:
            conn.execute("UPDATE rs_run_config SET is_active=0 WHERE strategy_id=? AND version<>?",
                         (strategy_id, int(version)))
        sets, args = ["updated_at=?", "updated_by=?"], [_now(), updated_by]
        if paper_enabled is not None:
            sets.append("paper_enabled=?")
            args.append(1 if paper_enabled else 0)
        if is_active is not None:
            sets.append("is_active=?")
            args.append(1 if is_active else 0)
        conn.execute(f"UPDATE rs_run_config SET {', '.join(sets)} WHERE strategy_id=? AND version=?",
                     (*args, strategy_id, int(version)))
    return get_run_config(strategy_id, int(version))


def list_run_configs() -> list[dict]:
    rows = _db().execute("SELECT strategy_id,version,paper_enabled,is_active,updated_at,updated_by "
                         "FROM rs_run_config ORDER BY strategy_id, version").fetchall()
    return [{"strategy_id": r[0], "version": int(r[1]), "paper_enabled": bool(r[2]),
             "is_active": bool(r[3]), "updated_at": r[4], "updated_by": r[5]} for r in rows]


def paper_enabled_versions() -> list[dict]:
    """启用了实时模拟的版本（含是否主力）。"""
    return [c for c in list_run_configs() if c["paper_enabled"]]


def active_versions() -> dict[str, int]:
    return {c["strategy_id"]: c["version"] for c in list_run_configs() if c["is_active"]}


# ---------------- 事件 / 成交 / 回合 ----------------
def record_events(events: list[dict], source: str) -> int:
    """批量落事件；event_id 确定性生成，重复写入被忽略（重启重放安全）。"""
    written = 0
    if not events:
        return 0
    with _db() as conn:
        for item in events:
            eid = item.get("event_id") or event_id(
                source, item["strategy_id"], int(item["version"]), item.get("code"),
                item["event_type"], item["occurred_at"], item.get("side"), item.get("stage"))
            cur = conn.execute(
                """INSERT OR IGNORE INTO rs_event
                   (event_id,day,source,strategy_id,version,code,event_type,side,stage,occurred_at,
                    price,quantity,reason,detail_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (eid, str(item.get("day") or item["occurred_at"])[:10], source,
                 item["strategy_id"], int(item["version"]), item.get("code"), item["event_type"],
                 item.get("side"), item.get("stage"), item["occurred_at"], item.get("price"),
                 item.get("quantity"), str(item.get("reason") or "")[:1000],
                 _json(item.get("detail") or {})))
            written += max(0, cur.rowcount)
    return written


_EVENT_COLUMNS = ("event_id", "day", "source", "strategy_id", "version", "code", "event_type",
                  "side", "stage", "occurred_at", "price", "quantity", "reason")


def list_events(source: str | None = None, strategy_id: str | None = None, version: int | None = None,
                day: str | None = None, event_type: str | None = None, limit: int = 300) -> list[dict]:
    sql, args = "SELECT " + ",".join(_EVENT_COLUMNS) + ",detail_json FROM rs_event WHERE 1=1", []
    for column, value in (("source", source), ("strategy_id", strategy_id), ("version", version),
                          ("day", day), ("event_type", event_type)):
        if value is not None:
            sql += f" AND {column}=?"
            args.append(value)
    sql += " ORDER BY occurred_at DESC, rowid DESC LIMIT ?"
    args.append(max(1, min(int(limit), 2000)))
    out = []
    for row in _db().execute(sql, args).fetchall():
        item = dict(zip(_EVENT_COLUMNS, row[:len(_EVENT_COLUMNS)], strict=False))
        item["version"] = int(item["version"])
        item["detail"] = _loads(row[len(_EVENT_COLUMNS)], {})
        out.append(item)
    return out


def record_fill(item: dict, source: str) -> None:
    """落一笔成交；同一(策略,券,方向,信号,Bar)只记一次。"""
    fill_id = item.get("fill_id") or uuid.uuid5(uuid.NAMESPACE_URL, "rs-fill:" + "|".join((
        source, item["strategy_id"], str(item["version"]), item["code"], item["side"],
        item["signal_at"], item["bar_end"]))).hex
    with _db() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO rs_fill
               (fill_id,source,strategy_id,version,trade_id,code,side,stage,signal_at,bar_at,bar_end,
                price,reference_price,quantity,fee,reason,detail_json,day)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fill_id, source, item["strategy_id"], int(item["version"]), item["trade_id"],
             item["code"], item["side"], item["stage"], item["signal_at"], item["bar_at"],
             item["bar_end"], float(item["price"]), float(item["reference_price"]),
             int(item["quantity"]), float(item["fee"]), str(item.get("reason") or "")[:1000],
             _json(item.get("detail") or {}), str(item.get("day") or item["bar_end"])[:10]))


_FILL_COLUMNS = ("fill_id", "source", "strategy_id", "version", "trade_id", "code", "side", "stage",
                 "signal_at", "bar_at", "bar_end", "price", "reference_price", "quantity", "fee",
                 "reason", "day")


def list_fills(source: str | None = None, strategy_id: str | None = None, version: int | None = None,
               day: str | None = None, code: str | None = None, limit: int = 500) -> list[dict]:
    sql, args = "SELECT " + ",".join(_FILL_COLUMNS) + ",detail_json FROM rs_fill WHERE 1=1", []
    for column, value in (("source", source), ("strategy_id", strategy_id), ("version", version),
                          ("day", day), ("code", code)):
        if value is not None:
            sql += f" AND {column}=?"
            args.append(value)
    sql += " ORDER BY bar_end DESC, rowid DESC LIMIT ?"
    args.append(max(1, min(int(limit), 3000)))
    out = []
    for row in _db().execute(sql, args).fetchall():
        item = dict(zip(_FILL_COLUMNS, row[:len(_FILL_COLUMNS)], strict=False))
        item["version"] = int(item["version"])
        item["detail"] = _loads(row[len(_FILL_COLUMNS)], {})
        out.append(item)
    return out


_TRADE_COLUMNS = ("trade_id", "source", "strategy_id", "version", "code", "entry_at", "exit_at",
                  "entry_price", "exit_price", "quantity", "pnl", "ret", "entry_fee", "exit_fee",
                  "bars_held", "peak_close", "max_gain", "exit_reason", "entry_reason", "day")


def record_trade(item: dict, source: str) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO rs_trade
               (trade_id,source,strategy_id,version,code,entry_at,exit_at,entry_price,exit_price,
                quantity,pnl,ret,entry_fee,exit_fee,bars_held,peak_close,max_gain,exit_reason,
                entry_reason,stages_json,day) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (item["trade_id"], source, item["strategy_id"], int(item["version"]), item["code"],
             item["entry_at"], item["exit_at"], float(item["entry_price"]), float(item["exit_price"]),
             int(item["quantity"]), float(item["pnl"]), float(item["ret"]), float(item["entry_fee"]),
             float(item["exit_fee"]), int(item["bars_held"]),
             _num_or_none(item.get("peak_close")), _num_or_none(item.get("max_gain")),
             str(item.get("exit_reason") or "")[:2000], str(item.get("entry_reason") or "")[:2000],
             _json(item.get("stages") or []), str(item.get("day") or item["exit_at"])[:10]))


def _num_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def list_trades(source: str | None = None, strategy_id: str | None = None, version: int | None = None,
                day: str | None = None, code: str | None = None, limit: int = 500) -> list[dict]:
    sql, args = "SELECT " + ",".join(_TRADE_COLUMNS) + ",stages_json FROM rs_trade WHERE 1=1", []
    for column, value in (("source", source), ("strategy_id", strategy_id), ("version", version),
                          ("day", day), ("code", code)):
        if value is not None:
            sql += f" AND {column}=?"
            args.append(value)
    sql += " ORDER BY exit_at DESC, rowid DESC LIMIT ?"
    args.append(max(1, min(int(limit), 3000)))
    out = []
    for row in _db().execute(sql, args).fetchall():
        item = dict(zip(_TRADE_COLUMNS, row[:len(_TRADE_COLUMNS)], strict=False))
        item["version"] = int(item["version"])
        item["stages"] = _loads(row[len(_TRADE_COLUMNS)], [])
        out.append(item)
    return out


def trade_metrics(source: str, strategy_id: str, version: int, day: str | None = None,
                  since: str | None = None) -> dict:
    """回合级汇总（已平仓）：笔数/胜率/盈亏/费用。day 指定单日；since 指定起始日（含）。"""
    sql = ("SELECT COUNT(*), SUM(pnl>0), SUM(pnl), SUM(entry_fee+exit_fee), AVG(ret), "
           "COALESCE(MIN(ret),0), COALESCE(MAX(ret),0) FROM rs_trade "
           "WHERE source=? AND strategy_id=? AND version=?")
    args: list = [source, strategy_id, int(version)]
    if day:
        sql += " AND day=?"
        args.append(day)
    if since:
        sql += " AND day>=?"
        args.append(str(since)[:10])
    row = _db().execute(sql, args).fetchone()
    count = int(row[0] or 0)
    return {"trades": count, "wins": int(row[1] or 0), "pnl": round(float(row[2] or 0), 2),
            "fees": round(float(row[3] or 0), 2),
            "win_rate": round(float(row[1] or 0) / count, 4) if count else 0.0,
            "avg_ret": round(float(row[4]), 6) if count and row[4] is not None else 0.0,
            "best_ret": round(float(row[5] or 0), 6), "worst_ret": round(float(row[6] or 0), 6)}


def daily_pnl(source: str, strategy_id: str, version: int, since: str | None = None,
              limit: int = 1000) -> list[dict]:
    """逐日已实现盈亏（升序）：用于计算模拟实测的回撤。"""
    sql = ("SELECT day, SUM(pnl), COUNT(*) FROM rs_trade WHERE source=? AND strategy_id=? AND version=?")
    args: list = [source, strategy_id, int(version)]
    if since:
        sql += " AND day>=?"
        args.append(str(since)[:10])
    sql += " GROUP BY day ORDER BY day LIMIT ?"
    args.append(max(1, int(limit)))
    return [{"day": r[0], "pnl": round(float(r[1] or 0), 2), "trades": int(r[2] or 0)}
            for r in _db().execute(sql, args).fetchall()]


def trading_days_with_trades(source: str, strategy_id: str, version: int) -> list[str]:
    rows = _db().execute("SELECT DISTINCT day FROM rs_trade WHERE source=? AND strategy_id=? "
                         "AND version=? ORDER BY day", (source, strategy_id, int(version))).fetchall()
    return [r[0] for r in rows]


# ---------------- 实时模拟的持仓与委托（重启恢复用） ----------------
def upsert_position(position: dict) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT INTO rs_position
               (position_id,strategy_id,version,code,trade_id,quantity,amount,entry_fee,first_fill_at,
                signal_at,stage_index,peak_close,bars_held,rounds,entry_reasons_json,status,
                opened_day,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(position_id) DO UPDATE SET
                 quantity=excluded.quantity, amount=excluded.amount, entry_fee=excluded.entry_fee,
                 first_fill_at=excluded.first_fill_at, signal_at=excluded.signal_at,
                 stage_index=excluded.stage_index, peak_close=excluded.peak_close,
                 bars_held=excluded.bars_held, rounds=excluded.rounds,
                 entry_reasons_json=excluded.entry_reasons_json, status=excluded.status,
                 updated_at=excluded.updated_at""",
            (position["position_id"], position["strategy_id"], int(position["version"]),
             position["code"], position["trade_id"], int(position["quantity"]),
             float(position["amount"]), float(position["entry_fee"]), position.get("first_fill_at"),
             position.get("signal_at"), int(position.get("stage_index") or 0),
             _num_or_none(position.get("peak_close")), int(position.get("bars_held") or 0),
             int(position.get("rounds") or 1), _json(position.get("entry_reasons") or []),
             position.get("status") or "open", position.get("opened_day") or "", _now()))


def list_positions(strategy_id: str | None = None, version: int | None = None,
                   status: str | None = "open") -> list[dict]:
    sql = ("SELECT position_id,strategy_id,version,code,trade_id,quantity,amount,entry_fee,"
           "first_fill_at,signal_at,stage_index,peak_close,bars_held,rounds,entry_reasons_json,"
           "status,opened_day,updated_at FROM rs_position WHERE 1=1")
    args: list = []
    if strategy_id:
        sql += " AND strategy_id=?"
        args.append(strategy_id)
    if version is not None:
        sql += " AND version=?"
        args.append(int(version))
    if status:
        sql += " AND status=?"
        args.append(status)
    out = []
    for row in _db().execute(sql, args).fetchall():
        out.append({"position_id": row[0], "strategy_id": row[1], "version": int(row[2]),
                    "code": row[3], "trade_id": row[4], "quantity": int(row[5]),
                    "amount": float(row[6]), "entry_fee": float(row[7]), "first_fill_at": row[8],
                    "signal_at": row[9], "stage_index": int(row[10]), "peak_close": row[11],
                    "bars_held": int(row[12]), "rounds": int(row[13]),
                    "entry_reasons": _loads(row[14], []), "status": row[15],
                    "opened_day": row[16], "updated_at": row[17]})
    return out


def upsert_order(order: dict) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT INTO rs_order
               (order_id,strategy_id,version,code,side,stage,quantity,filled,signal_at,expires_at,
                status,reason,detail_json,trade_id,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(order_id) DO UPDATE SET
                 filled=excluded.filled, status=excluded.status, trade_id=excluded.trade_id,
                 updated_at=excluded.updated_at""",
            (order["order_id"], order["strategy_id"], int(order["version"]), order["code"],
             order["side"], order["stage"], int(order["quantity"]), int(order.get("filled") or 0),
             order["signal_at"], order["expires_at"], order["status"],
             str(order.get("reason") or "")[:1000], _json(order.get("detail") or {}),
             order.get("trade_id"), order.get("created_at") or _now(), _now()))


def list_orders(strategy_id: str | None = None, version: int | None = None,
                status: str | None = "pending") -> list[dict]:
    sql = ("SELECT order_id,strategy_id,version,code,side,stage,quantity,filled,signal_at,"
           "expires_at,status,trade_id,detail_json,created_at FROM rs_order WHERE 1=1")
    args: list = []
    if strategy_id:
        sql += " AND strategy_id=?"
        args.append(strategy_id)
    if version is not None:
        sql += " AND version=?"
        args.append(int(version))
    if status:
        sql += " AND status=?"
        args.append(status)
    out = []
    for row in _db().execute(sql, args).fetchall():
        out.append({"order_id": row[0], "strategy_id": row[1], "version": int(row[2]),
                    "code": row[3], "side": row[4], "stage": row[5], "quantity": int(row[6]),
                    "filled": int(row[7]), "signal_at": row[8], "expires_at": row[9],
                    "status": row[10], "trade_id": row[11], "detail": _loads(row[12], {}),
                    "created_at": row[13]})
    return out


# ---------------- 模拟账户现金（重启恢复用） ----------------
def save_account(strategy_id: str, version: int, source: str, cash: float, initial_cash: float) -> None:
    with _db() as conn:
        conn.execute("INSERT OR REPLACE INTO rs_account(strategy_id,version,source,cash,initial_cash,"
                     "updated_at) VALUES (?,?,?,?,?,?)",
                     (strategy_id, int(version), source, float(cash), float(initial_cash), _now()))


def get_account(strategy_id: str, version: int, source: str) -> dict | None:
    row = _db().execute("SELECT cash,initial_cash,updated_at FROM rs_account WHERE strategy_id=? "
                        "AND version=? AND source=?", (strategy_id, int(version), source)).fetchone()
    if not row:
        return None
    return {"cash": float(row[0]), "initial_cash": float(row[1]), "updated_at": row[2]}


# ---------------- 回测 / 复盘 / 迭代 ----------------
def save_backtest(run_id: str, *, bar_minutes: int, window_start: str | None, window_end: str | None,
                  days: int, universe: int, results: dict, note: str = "") -> None:
    with _db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO rs_backtest(run_id,created_at,bar_minutes,window_start,window_end,"
            "days,universe,results_json,note) VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, _now(), int(bar_minutes), window_start, window_end, int(days), int(universe),
             _json(results), note[:500]))


def list_recent_backtest_ids(limit: int = 30) -> list[str]:
    rows = _db().execute(
        "SELECT run_id FROM rs_backtest ORDER BY created_at DESC LIMIT ?",
        (max(1, min(int(limit), 500)),),
    ).fetchall()
    return [str(row[0]) for row in rows]


def get_backtest(run_id: str) -> dict | None:
    row = _db().execute("SELECT run_id,created_at,bar_minutes,window_start,window_end,days,universe,"
                        "results_json,note FROM rs_backtest WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return None
    return {"run_id": row[0], "created_at": row[1], "bar_minutes": int(row[2]),
            "window_start": row[3], "window_end": row[4], "days": int(row[5]),
            "universe": int(row[6]), "results": _loads(row[7], {}), "note": row[8]}


def latest_backtest(strategy_id: str, version: int) -> dict | None:
    """某版本最近一次回测的指标摘要（按创建时间倒序扫描）。"""
    for row in _db().execute("SELECT results_json FROM rs_backtest ORDER BY created_at DESC LIMIT 30"
                             ).fetchall():
        results = _loads(row[0], {})
        for item in results.get("sets", []):
            if item.get("strategy_id") == strategy_id and int(item.get("version") or 0) == int(version):
                return item
    return None


def save_review(day: str, strategy_id: str, version: int, review: dict) -> None:
    with _db() as conn:
        conn.execute("INSERT OR REPLACE INTO rs_review(day,strategy_id,version,generated_at,review_json)"
                     " VALUES (?,?,?,?,?)", (day, strategy_id, int(version), _now(), _json(review)))


def get_review(day: str, strategy_id: str, version: int) -> dict | None:
    row = _db().execute("SELECT generated_at,review_json FROM rs_review WHERE day=? AND strategy_id=? "
                        "AND version=?", (day, strategy_id, int(version))).fetchone()
    if not row:
        return None
    return {"day": day, "strategy_id": strategy_id, "version": int(version),
            "generated_at": row[0], **(_loads(row[1], {}) or {})}


def list_reviews(limit: int = 200) -> list[dict]:
    """已有复盘报告清单（按生成日倒序），供复盘页选择策略集/版本/日期。"""
    rows = _db().execute("SELECT day,strategy_id,version,generated_at FROM rs_review "
                         "ORDER BY day DESC, strategy_id, version DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [{"day": r[0], "strategy_id": r[1], "version": int(r[2]), "generated_at": r[3]} for r in rows]


def latest_review(strategy_id: str, version: int | None = None) -> dict | None:
    sql = "SELECT day,generated_at,review_json FROM rs_review WHERE strategy_id=?"
    args: list = [strategy_id]
    if version is not None:
        sql += " AND version=?"
        args.append(int(version))
    row = _db().execute(sql + " ORDER BY day DESC LIMIT 1", args).fetchone()
    if not row:
        return None
    return {"day": row[0], "strategy_id": strategy_id, "generated_at": row[1],
            **(_loads(row[2], {}) or {})}


def save_iteration(iteration_id: str, *, day: str, strategy_id: str, from_version: int,
                   to_version: int | None, attribution: dict, candidates: list, guards: dict,
                   decision: str, note: str = "") -> None:
    with _db() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO rs_iteration
               (iteration_id,day,strategy_id,from_version,to_version,created_at,attribution_json,
                candidates_json,guards_json,decision,note) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (iteration_id, day, strategy_id, int(from_version), to_version, _now(), _json(attribution),
             _json(candidates), _json(guards), decision, note[:1000]))


def get_iteration(iteration_id: str) -> dict | None:
    row = _db().execute(
        "SELECT iteration_id,day,strategy_id,from_version,to_version,created_at,attribution_json,"
        "candidates_json,guards_json,decision,note FROM rs_iteration WHERE iteration_id=?",
        (iteration_id,)).fetchone()
    if not row:
        return None
    return {"iteration_id": row[0], "day": row[1], "strategy_id": row[2],
            "from_version": int(row[3]), "to_version": row[4], "created_at": row[5],
            "attribution": _loads(row[6], {}), "candidates": _loads(row[7], []),
            "guards": _loads(row[8], {}), "decision": row[9], "note": row[10]}


def list_iterations(strategy_id: str | None = None, limit: int = 100) -> list[dict]:
    sql, args = ("SELECT iteration_id FROM rs_iteration", [])
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args.append(strategy_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, int(limit)))
    return [item for item in (get_iteration(r[0]) for r in _db().execute(sql, args).fetchall()) if item]


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
