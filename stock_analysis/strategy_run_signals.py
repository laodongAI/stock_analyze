# -*- coding: utf-8 -*-
"""Idempotent, run-scoped signal scheduler for PAPER_ONLY combinations.

This first scheduler stage creates confirmed signal records only. It never queues
orders or changes run lifecycle state; next-bar execution remains a separate gate.
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from . import (store, strategy_run_lifecycle, strategy_combo_adapter, strategy_repository,
               strategy_run_ledger)
from . import strategy_run_bars, strategy_set_rules, strategy_sell_policy

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
SIGNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_run_signal (
  signal_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  code TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_timestamp TEXT NOT NULL,
  strategy_version TEXT NOT NULL,
  side TEXT NOT NULL,
  signal_type TEXT NOT NULL,
  status TEXT NOT NULL,
  reason TEXT NOT NULL,
  indicators_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_run_signal_identity
  ON strategy_run_signal(run_id,code,timeframe,bar_timestamp,strategy_version);
CREATE INDEX IF NOT EXISTS idx_run_signal_pending
  ON strategy_run_signal(run_id,status,bar_timestamp);
"""


def ensure_schema() -> None:
    with store.connect() as conn:
        conn.executescript(SIGNAL_SCHEMA)
        # Upgrade rows written by an earlier signal-key revision before creating the
        # stricter five-part idempotency index. Keep the earliest audited decision.
        conn.execute("""DELETE FROM strategy_run_signal WHERE rowid NOT IN (
            SELECT MIN(rowid) FROM strategy_run_signal
            GROUP BY run_id,code,timeframe,bar_timestamp,strategy_version
        )""")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_run_signal_identity
            ON strategy_run_signal(run_id,code,timeframe,bar_timestamp,strategy_version)""")


def _exchange_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=EXCHANGE_TZ)
        return dt.astimezone(EXCHANGE_TZ)
    except (TypeError, ValueError):
        return None


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=str)


def _strategy_version_key(run: dict[str, Any]) -> str:
    combo = strategy_repository.get_version(run["combination_id"], run["combination_version"])
    if not combo:
        raise ValueError("运行实例引用的组合策略版本不存在")
    definition = (combo.get("snapshot") or {}).get("definition") or {}
    refs = definition.get("refs") or {}
    parts = [f'{run["combination_id"]}@{run["combination_version"]}']
    for kind in ("selection", "buy", "sell", "risk"):
        ref = refs.get(kind) or {}
        parts.append(f'{ref.get("strategy_id", "")}@{ref.get("version", "")}')
    return "|".join(parts)


def _load_bars(conn, asset: str, code: str, limit: int = 600) -> pd.DataFrame:
    rows = conn.execute(
        """SELECT dt,open,high,low,close,volume FROM minute_bar
           WHERE asset=? AND code=? AND period='5m'
           ORDER BY dt DESC LIMIT ?""", (asset, str(code), max(36, min(int(limit), 1000)))
    ).fetchall()
    if not rows:
        return pd.DataFrame(columns=["dt", "open", "high", "low", "close", "volume"])
    return pd.DataFrame([dict(zip(("dt", "open", "high", "low", "close", "volume"), row))
                         for row in reversed(rows)])


def _stock_code(conn, bond_code: str) -> str | None:
    for table in ("bond_profile", "universe"):
        try:
            row = conn.execute(f"SELECT stock_code FROM {table} WHERE code=?",
                               (str(bond_code),)).fetchone()
            if row and row[0]:
                return str(row[0])
        except Exception:
            continue
    return None


def _indicator_pair(frame: pd.DataFrame) -> dict[str, Any]:
    if frame is None or len(frame) < 36:
        return {"ready": False, "reason": "MACD/KDJ至少需要36根完整Bar"}
    close = pd.to_numeric(frame["close"], errors="coerce")
    high = pd.to_numeric(frame["high"], errors="coerce")
    low = pd.to_numeric(frame["low"], errors="coerce")
    if close.isna().any() or high.isna().any() or low.isna().any():
        return {"ready": False, "reason": "OHLC数据存在空值"}
    fast = close.ewm(span=12, adjust=False, min_periods=12).mean()
    slow = close.ewm(span=26, adjust=False, min_periods=26).mean()
    dif = fast - slow
    dea = dif.ewm(span=9, adjust=False, min_periods=9).mean()
    hist = (dif - dea) * 2
    ll = low.rolling(9, min_periods=9).min()
    hh = high.rolling(9, min_periods=9).max()
    span = (hh - ll).replace(0, float("nan"))
    rsv = ((close - ll) / span * 100).fillna(50)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d
    if any(pd.isna(x.iloc[-1]) for x in (dif, dea, hist, k, d, j)):
        return {"ready": False, "reason": "指标尚未形成"}
    return {
        "ready": True, "dif": float(dif.iloc[-1]), "dea": float(dea.iloc[-1]),
        "prev_dif": float(dif.iloc[-2]), "prev_dea": float(dea.iloc[-2]),
        "hist": float(hist.iloc[-1]), "prev_hist": float(hist.iloc[-2]),
        "k": float(k.iloc[-1]), "d": float(d.iloc[-1]), "j": float(j.iloc[-1]),
        "golden_cross": bool(dif.iloc[-2] <= dea.iloc[-2] and dif.iloc[-1] > dea.iloc[-1]),
        "dead_cross": bool(dif.iloc[-2] >= dea.iloc[-2] and dif.iloc[-1] < dea.iloc[-1]),
    }


def _persist_signal(conn, *, run_id: str, code: str, timeframe: str,
                    bar_timestamp: str, strategy_version: str, side: str,
                    signal_type: str, reason: str, indicators: dict[str, Any]) -> bool:
    signal_id = hashlib.sha256(
        "|".join((run_id, code, timeframe, bar_timestamp, strategy_version)).encode()
    ).hexdigest()
    inserted = conn.execute(
        """INSERT OR IGNORE INTO strategy_run_signal
           (signal_id,run_id,code,timeframe,bar_timestamp,strategy_version,side,
            signal_type,status,reason,indicators_json,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (signal_id, run_id, code, timeframe, bar_timestamp, strategy_version,
         side, signal_type, "confirmed", reason, _json(indicators),
         datetime.now(EXCHANGE_TZ).isoformat(timespec="seconds")),
    ).rowcount
    if inserted:
        conn.execute(
            """INSERT OR IGNORE INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES(?,?,?,'STRATEGY_SIGNAL',?,?)""",
            (signal_id, run_id, bar_timestamp, code,
             _json({"signal_id": signal_id, "side": side, "signal_type": signal_type,
                    "timeframe": timeframe, "strategy_version": strategy_version,
                    "reason": reason, "paper_only": True})),
        )
    return bool(inserted)


def scan_run(run_id: str, *, now: datetime | None = None,
             bars_limit: int = 600) -> dict[str, Any]:
    """Evaluate the latest completed 5m bar for the frozen ten-code universe."""
    run = strategy_run_lifecycle.get_run(run_id)
    if run["state"] != "prepared":
        raise ValueError("只有prepared状态的运行实例允许扫描信号")
    universe = run["universe"]
    if len(universe) != 10:
        raise ValueError("运行实例固定标的清单必须恰好10只")
    compiled = strategy_combo_adapter.compile_four_part_combination(
        run["combination_id"], run["combination_version"], run["selection_run_id"])
    strategy_version = _strategy_version_key(run)
    current = now or datetime.now(EXCHANGE_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=EXCHANGE_TZ)
    else:
        current = current.astimezone(EXCHANGE_TZ)

    ensure_schema()
    conn = store.connect()
    created = []
    diagnostics = []
    try:
        for item in universe:
            code = str(item["code"])
            bond = _load_bars(conn, "bond", code, bars_limit)
            if len(bond) < 36:
                diagnostics.append({"code": code, "ready": False, "reason": "5分钟历史不足36根"})
                continue
            latest_at = _exchange_dt(bond.iloc[-1]["dt"])
            if latest_at is None or latest_at > current:
                diagnostics.append({"code": code, "ready": False, "reason": "最新5分钟Bar时间戳异常或位于未来"})
                continue
            age = (current - latest_at).total_seconds()
            if age < 0 or age > 420:
                diagnostics.append({"code": code, "ready": False, "reason": "最新5分钟Bar过期"})
                continue

            stock_code = _stock_code(conn, code)
            stock = _load_bars(conn, "stock", stock_code, bars_limit) if stock_code else None
            index = _load_bars(conn, "index", "399006", bars_limit)
            frame = strategy_set_rules.build_decision_frame(bond, stock, index)
            if frame.empty:
                diagnostics.append({"code": code, "ready": False, "reason": "规则决策帧未就绪"})
                continue
            frame = frame.loc[frame["dt"] <= pd.Timestamp(latest_at.replace(tzinfo=None))]
            if frame.empty:
                diagnostics.append({"code": code, "ready": False, "reason": "无可确认的已完成Bar"})
                continue
            signals = strategy_set_rules.rule_signals(frame, compiled.strategy_set.rules)
            idx = len(frame) - 1
            bar_timestamp = latest_at.isoformat()
            indicators_5m = _indicator_pair(bond)
            bars30 = strategy_run_bars.aggregate_30m(
                bond.to_dict("records"), now=current)["bars_30m"]
            frame30 = pd.DataFrame(bars30)
            indicators_30m = _indicator_pair(frame30.rename(columns={"bar_end": "dt"})) if len(frame30) >= 36 else {
                "ready": False, "reason": "完整30分钟Bar不足36根"}
            evidence = {"bar_5m": bar_timestamp, "macd_kdj_5m": indicators_5m,
                        "macd_kdj_30m": indicators_30m,
                        "index_available": bool(not index.empty),
                        "stock_code": stock_code, "rule_engine": "rule_set_v1"}

            # Resolve one decision per (run,code,timeframe,bar,strategy-version).
            # Exit has priority over entry so one bar can never create opposing actions.
            sell_candidate = None
            if bool(signals["sell_rule"][idx]) and indicators_5m.get("ready"):
                sell_candidate = {
                    "side": "SELL", "signal_type": "legacy_sell_rule",
                    "reason": "策略版本规则：15分钟KDJ顶部拐头、5分钟MACD绿柱及前低确认",
                    "indicators": evidence,
                }

            if compiled.sell_policy is not None:
                position = strategy_run_ledger.get_position(run_id, code)
                if position and position["quantity"] > 0 and indicators_5m.get("ready") and indicators_30m.get("ready"):
                    snapshot = {
                        "ready": True,
                        "dif5": indicators_5m["dif"], "dea5": indicators_5m["dea"],
                        "prev_dif5": indicators_5m["prev_dif"], "prev_dea5": indicators_5m["prev_dea"],
                        "hist5": indicators_5m["hist"], "j": indicators_5m["j"],
                        "trend_ready": True,
                        "dif30": indicators_30m["dif"], "dea30": indicators_30m["dea"],
                        "prev_dif30": indicators_30m["prev_dif"], "prev_dea30": indicators_30m["prev_dea"],
                        "hist30": indicators_30m["hist"], "prev_hist30": indicators_30m["prev_hist"],
                    }
                    decision = strategy_sell_policy.evaluate_macd_exit(
                        compiled.sell_policy, snapshot,
                        position["payload"].get("macd_exit_state") or {},
                        avg_entry_price=position["avg_price"],
                        close=float(bond.iloc[-1]["close"]),
                        peak_close=float(position["payload"].get("peak_close") or bond.iloc[-1]["close"]))
                    if decision.get("action") in ("exit_all", "exit_partial"):
                        sell_candidate = {
                            "side": "SELL",
                            "signal_type": str(decision.get("stage") or "macd_exit"),
                            "reason": str(decision.get("reason") or "MACD/KDJ退出策略确认"),
                            "indicators": evidence | {"sell_decision": decision},
                        }

            candidate = sell_candidate
            if candidate is None and indicators_5m.get("ready") and indicators_30m.get("ready") \
                    and indicators_30m["dif"] >= indicators_30m["dea"]:
                for name in ("buy1", "buy2", "buy3"):
                    if bool(signals[name][idx]):
                        candidate = {
                            "side": "BUY", "signal_type": name,
                            "reason": {"buy1": "入场形态/节点条件确认",
                                       "buy2": "反弹/动量条件确认",
                                       "buy3": "正股联动与均线条件确认"}[name],
                            "indicators": evidence | {"buy_30m_gate": "bullish"},
                        }
                        break

            if candidate is not None:
                inserted = _persist_signal(
                    conn, run_id=run_id, code=code, timeframe="5m",
                    bar_timestamp=bar_timestamp, strategy_version=strategy_version,
                    side=candidate["side"], signal_type=candidate["signal_type"],
                    reason=candidate["reason"], indicators=candidate["indicators"])
                if inserted:
                    created.append({"code": code, "side": candidate["side"],
                                    "signal_type": candidate["signal_type"],
                                    "bar_timestamp": bar_timestamp})
            diagnostics.append({"code": code, "ready": True, "bar_timestamp": bar_timestamp,
                                "buy_30m_gate": bool(indicators_30m.get("ready") and indicators_30m.get("dif", -math.inf) >= indicators_30m.get("dea", math.inf)),
                                "signals": {name: bool(values[idx]) for name, values in signals.items()
                                            if name in ("buy1", "buy2", "buy3", "sell_rule")},
                                "indicators_5m_ready": indicators_5m.get("ready"),
                                "indicators_30m_ready": indicators_30m.get("ready")})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        # store.connect() is a thread-local managed connection; do not close it here.
        pass
    return {"run_id": run_id, "scanned_count": len(diagnostics),
            "created_count": len(created), "created": created,
            "diagnostics": diagnostics, "strategy_version": strategy_version,
            "execution_connected": False, "paper_only": True,
            "note": "信号在5分钟Bar收盘后确认并幂等保存；本接口不生成委托，不代表成交。"}


def list_signals(run_id: str, *, limit: int = 200,
                 status: str | None = None) -> list[dict[str, Any]]:
    """List signal history scoped to one run instance."""
    ensure_schema()
    query = """SELECT signal_id,code,timeframe,bar_timestamp,strategy_version,
                      side,signal_type,status,reason,indicators_json,created_at
               FROM strategy_run_signal WHERE run_id=?"""
    args: list[Any] = [str(run_id)]
    if status:
        query += " AND status=?"
        args.append(str(status))
    query += " ORDER BY bar_timestamp DESC,code LIMIT ?"
    args.append(max(1, min(int(limit), 1000)))
    rows = store.connect().execute(query, args).fetchall()
    return [{
        "signal_id": row[0], "run_id": str(run_id), "code": row[1],
        "timeframe": row[2], "bar_timestamp": row[3],
        "strategy_version": row[4], "side": row[5], "signal_type": row[6],
        "status": row[7], "reason": row[8],
        "indicators": json.loads(row[9] or "{}"), "created_at": row[10],
    } for row in rows]
