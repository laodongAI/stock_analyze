# -*- coding: utf-8 -*-
"""融合策略实时决策与模拟交易账本。

本模块不连接真实券商、不发真实委托。实时评估只接受带时间戳的行情快照，
并执行数据新鲜度、市场状态、策略版本、流动性和账户风险闸门。
"""
from __future__ import annotations

import json
import hashlib
import math
import sqlite3
import uuid
from contextvars import ContextVar
import pandas as pd
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from stock_analysis import store

# A repository instance receives the V1 connection provider from the Composition Root.
# ContextVar scopes the provider to one repository call and is safe across concurrent
# asyncio tasks and threads; legacy class-level calls retain the store compatibility path.
_v1_connection_factory: ContextVar[Any | None] = ContextVar(
    "fusion_paper_v1_connection_factory", default=None,
)


def _connect(connection_factory=None):
    factory = connection_factory or _v1_connection_factory.get()
    return factory() if factory is not None else store.connect()


from stock_analysis.log import get_logger

log = get_logger("fusion_live")

# ---- 实盘审批门禁阈值（env 可覆盖；语义见 approval_gate）----
import os as _os
GATE_MIN_DAYS = int(_os.environ.get("SA_GATE_MIN_DAYS", "5"))        # 模拟验证最少天数
GATE_MIN_TRADES = int(_os.environ.get("SA_GATE_MIN_TRADES", "10"))   # 已平仓最少笔数
GATE_MIN_WINRATE = float(_os.environ.get("SA_GATE_MIN_WINRATE", "0.45"))
GATE_MIN_AVG_PNL = float(_os.environ.get("SA_GATE_MIN_AVG_PNL", "-0.002"))  # 单笔均亏下限（元/张）

SCHEMA = """
CREATE TABLE IF NOT EXISTS fusion_paper_event (
  event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, code TEXT NOT NULL,
  strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  occurred_at TEXT NOT NULL, market_regime TEXT NOT NULL,
  signal_score REAL, price REAL, quantity INTEGER, amount REAL,
  pnl REAL, reason TEXT, payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_code_time
  ON fusion_paper_event(code, occurred_at);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_type_time
  ON fusion_paper_event(event_type, occurred_at);
CREATE TABLE IF NOT EXISTS fusion_paper_position (
  position_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  code TEXT NOT NULL, market_regime TEXT NOT NULL, variant_key TEXT NOT NULL,
  entry_at TEXT NOT NULL, entry_price REAL NOT NULL, quantity INTEGER NOT NULL,
  entry_fee REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'open',
  exit_at TEXT, exit_price REAL, exit_fee REAL, realized_pnl REAL,
  exit_quantity INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_position_status
  ON fusion_paper_position(status, code);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fusion_paper_open_position
  ON fusion_paper_position(strategy_id, code) WHERE status='open';
CREATE TABLE IF NOT EXISTS fusion_live_approval (
  strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  regime TEXT NOT NULL, variant_key TEXT NOT NULL,
  risk_profile TEXT NOT NULL, evidence_json TEXT NOT NULL,
  approved INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
  PRIMARY KEY(strategy_id, strategy_version, regime)
 );
CREATE TABLE IF NOT EXISTS fusion_paper_order (
  order_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  code TEXT NOT NULL, market_regime TEXT NOT NULL, variant_key TEXT NOT NULL,
  signal_at TEXT NOT NULL, expires_at TEXT NOT NULL, requested_quantity INTEGER NOT NULL,
  filled_quantity INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
  position_id TEXT,
  signal_key TEXT,
  side TEXT NOT NULL DEFAULT 'BUY',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_order_status
  ON fusion_paper_order(status, signal_at);
CREATE TABLE IF NOT EXISTS fusion_paper_fill (
  fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, bar_at TEXT NOT NULL,
  price REAL NOT NULL, quantity INTEGER NOT NULL, fee REAL NOT NULL,
  slippage REAL NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(order_id, bar_at),
  FOREIGN KEY(order_id) REFERENCES fusion_paper_order(order_id)
);
CREATE TABLE IF NOT EXISTS fusion_paper_no_fill (
  no_fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, bar_at TEXT NOT NULL,
  reason TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(order_id, bar_at, reason),
  FOREIGN KEY(order_id) REFERENCES fusion_paper_order(order_id)
);
CREATE TABLE IF NOT EXISTS fusion_paper_order_event (
  event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, event_type TEXT NOT NULL,
  occurred_at TEXT NOT NULL, status TEXT NOT NULL,
  requested_quantity INTEGER NOT NULL, filled_quantity INTEGER NOT NULL,
  remaining_quantity INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL,
  FOREIGN KEY(order_id) REFERENCES fusion_paper_order(order_id)
);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_order_event_time
  ON fusion_paper_order_event(order_id, occurred_at);
CREATE TABLE IF NOT EXISTS fusion_paper_degradation_alert (
  alert_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  market_regime TEXT NOT NULL, variant_key TEXT NOT NULL, code TEXT NOT NULL,
  window_start TEXT NOT NULL, window_end TEXT NOT NULL, sample_count INTEGER NOT NULL,
  metric TEXT NOT NULL, observed_value REAL NOT NULL, baseline_value REAL NOT NULL,
  confidence_lower REAL, confidence_upper REAL, reason TEXT NOT NULL,
  evaluated_at TEXT NOT NULL,
  UNIQUE(strategy_id,strategy_version,market_regime,variant_key,code,window_end,metric)
);
CREATE TABLE IF NOT EXISTS fusion_paper_account (
  account_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL,
  strategy_version INTEGER NOT NULL, initial_cash REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(strategy_id,strategy_version)
);
CREATE TABLE IF NOT EXISTS fusion_manual_account (
  account_id TEXT PRIMARY KEY, account_name TEXT NOT NULL UNIQUE,
  initial_cash REAL NOT NULL, available_cash REAL NOT NULL,
  frozen_cash REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fusion_manual_position (
  position_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,
  quantity INTEGER NOT NULL, average_cost REAL NOT NULL, entry_fee REAL NOT NULL DEFAULT 0,
  last_price REAL NOT NULL, realized_pnl REAL NOT NULL DEFAULT 0,
  opened_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(account_id,code),
  FOREIGN KEY(account_id) REFERENCES fusion_manual_account(account_id)
);
CREATE TABLE IF NOT EXISTS fusion_manual_order (
  order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, code TEXT NOT NULL,
  side TEXT NOT NULL, order_type TEXT NOT NULL DEFAULT 'LIMIT',
  limit_price REAL NOT NULL, requested_quantity INTEGER NOT NULL,
  filled_quantity INTEGER NOT NULL DEFAULT 0, reserved_cash REAL NOT NULL DEFAULT 0,
  reserved_quantity INTEGER NOT NULL DEFAULT 0, stop_price REAL, risk_amount REAL, risk_pct REAL,
  status TEXT NOT NULL DEFAULT 'pending', signal_at TEXT NOT NULL,
  expires_at TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY(account_id) REFERENCES fusion_manual_account(account_id)
);
CREATE INDEX IF NOT EXISTS idx_fusion_manual_order_status
  ON fusion_manual_order(status,signal_at);
CREATE TABLE IF NOT EXISTS fusion_manual_fill (
  fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, bar_at TEXT NOT NULL,
  price REAL NOT NULL, quantity INTEGER NOT NULL, fee REAL NOT NULL DEFAULT 0,
  slippage REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  UNIQUE(order_id,bar_at),
  FOREIGN KEY(order_id) REFERENCES fusion_manual_order(order_id)
);
CREATE TABLE IF NOT EXISTS fusion_manual_stop (
  stop_id TEXT PRIMARY KEY, parent_order_id TEXT NOT NULL UNIQUE,
  account_id TEXT NOT NULL, code TEXT NOT NULL, stop_price REAL NOT NULL,
  requested_quantity INTEGER NOT NULL DEFAULT 0, filled_quantity INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active', last_checked_at TEXT,
  triggered_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY(parent_order_id) REFERENCES fusion_manual_order(order_id)
);
CREATE INDEX IF NOT EXISTS idx_fusion_manual_stop_status
  ON fusion_manual_stop(status,account_id,code);
CREATE TABLE IF NOT EXISTS fusion_manual_stop_fill (
  fill_id TEXT PRIMARY KEY, stop_id TEXT NOT NULL, bar_at TEXT NOT NULL,
  price REAL NOT NULL, quantity INTEGER NOT NULL, fee REAL NOT NULL DEFAULT 0,
  slippage REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  UNIQUE(stop_id,bar_at),
  FOREIGN KEY(stop_id) REFERENCES fusion_manual_stop(stop_id)
);
"""


def ensure_schema(connection_factory=None) -> None:
    conn = _connect(connection_factory)
    try:
        # executescript commits any transaction already open on the connection.
        # Put BEGIN IMMEDIATE inside the script so the complete DDL + forward
        # migrations below stay in one SQLite transaction and serialize workers.
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        # 兼容既有委托表：新增持仓关联与幂等键；旧委托保留空键，不因历史重复而迁移失败。
        columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_paper_order)")}
        if "position_id" not in columns:
            conn.execute("ALTER TABLE fusion_paper_order ADD COLUMN position_id TEXT")
        if "signal_key" not in columns:
            conn.execute("ALTER TABLE fusion_paper_order ADD COLUMN signal_key TEXT")
        if "side" not in columns:
            conn.execute("ALTER TABLE fusion_paper_order ADD COLUMN side TEXT NOT NULL DEFAULT 'BUY'")
        manual_order_columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_manual_order)")}
        if "reserved_quantity" not in manual_order_columns:
            conn.execute("ALTER TABLE fusion_manual_order ADD COLUMN reserved_quantity INTEGER NOT NULL DEFAULT 0")
        if "stop_price" not in manual_order_columns:
            conn.execute("ALTER TABLE fusion_manual_order ADD COLUMN stop_price REAL")
        if "risk_amount" not in manual_order_columns:
            conn.execute("ALTER TABLE fusion_manual_order ADD COLUMN risk_amount REAL")
        if "risk_pct" not in manual_order_columns:
            conn.execute("ALTER TABLE fusion_manual_order ADD COLUMN risk_pct REAL")
        position_columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_paper_position)")}
        if "exit_quantity" not in position_columns:
            conn.execute("ALTER TABLE fusion_paper_position ADD COLUMN exit_quantity INTEGER NOT NULL DEFAULT 0")
        # 历史直接平仓记录没有卖出数量列；兼容列已迁移但旧行尚未回填的中间版本。
        # closed 且 exit_quantity=0 不可能是有效的部分卖出记录，按原数量回填，不改写历史盈亏。
        conn.execute("""UPDATE fusion_paper_position SET exit_quantity=quantity
                        WHERE status='closed' AND exit_quantity=0 AND quantity>0""")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_fusion_paper_order_signal_key
            ON fusion_paper_order(signal_key) WHERE signal_key IS NOT NULL""")
        # 模拟账户以策略版本隔离；仅在旧索引仍缺少strategy_version时执行一次迁移。
        position_index = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_fusion_paper_open_position'"
        ).fetchone()
        if not position_index or "strategy_version" not in str(position_index[0] or ""):
            conn.execute("DROP INDEX IF EXISTS uq_fusion_paper_open_position")
            conn.execute("""CREATE UNIQUE INDEX uq_fusion_paper_open_position
                ON fusion_paper_position(strategy_id,strategy_version,code) WHERE status='open'""")
        conn.commit()
    except Exception:
        conn.rollback()
        raise

def _record_paper_order_event(conn, order_id: str, event_type: str,
                              occurred_at: str, status: str,
                              requested_quantity: int, filled_quantity: int,
                              reason: str = "", payload: dict | None = None) -> str:
    """在订单状态事务内追加不可覆盖的生命周期事件。"""
    event_id = uuid.uuid4().hex
    requested = int(requested_quantity)
    filled = int(filled_quantity)
    conn.execute(
        """INSERT INTO fusion_paper_order_event
           (event_id,order_id,event_type,occurred_at,status,requested_quantity,
            filled_quantity,remaining_quantity,reason,payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (event_id, str(order_id), str(event_type), str(occurred_at), str(status),
         requested, filled, max(0, requested-filled), str(reason or ""),
         json.dumps(payload or {}, ensure_ascii=False, default=str)),
    )
    return event_id

def _finite(value: Any, label: str, minimum: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是有效数字") from exc
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{label}必须是大于等于{minimum}的有限数字")
    return result


def evaluate_live_candidate(snapshot: dict, account: dict, policy: dict,
                            approval: dict | None = None) -> dict:
    """对单只转债做可解释的实时准入与仓位评估，不生成真实委托。"""
    if not isinstance(snapshot, dict) or not isinstance(account, dict):
        raise ValueError("行情快照和账户信息必须是对象")
    code = str(snapshot.get("code", "")).strip()
    if not code:
        raise ValueError("缺少转债代码")
    as_of = snapshot.get("as_of")
    try:
        stamp = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - stamp.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        raise ValueError("行情as_of必须是ISO-8601时间戳")
    max_age = _finite(policy.get("max_quote_age_seconds", 30), "最大行情年龄", 1)
    price = _finite(snapshot.get("price"), "转债价格", 0.01)
    volume = _finite(snapshot.get("volume"), "成交量")
    amount = _finite(snapshot.get("amount"), "成交额")
    try:
        premium = float(snapshot.get("premium"))
    except (TypeError, ValueError) as exc:
        raise ValueError("转股溢价率必须是有效数字") from exc
    if not math.isfinite(premium):
        raise ValueError("转股溢价率必须是有限数字")
    issue_scale = _finite(snapshot.get("remaining_scale"), "剩余规模")
    score = _finite(snapshot.get("signal_score"), "信号评分")
    if score > 1:
        raise ValueError("信号评分必须在0~1之间")
    regime = str(snapshot.get("market_regime", "unknown"))
    strategy_id = str(snapshot.get("strategy_id", ""))
    version = int(snapshot.get("strategy_version", 0))
    variant = str(snapshot.get("variant_key", ""))
    reasons = []
    if (stamp.astimezone(timezone.utc) - now).total_seconds() > 5:
        reasons.append("行情时间戳来自未来，拒绝使用")
    if age > max_age:
        reasons.append("行情数据过期")
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        reasons.append("市场状态未知，禁止新开仓")
    if snapshot.get("price_anomaly"):
        reasons.append("价格异常标记")
    max_price = policy.get("max_price")
    min_price = policy.get("min_price")
    if max_price is not None and price > _finite(max_price, "最高价格", 0.01):
        reasons.append("价格超过策略上限")
    if min_price is not None and price < _finite(min_price, "最低价格", 0.01):
        reasons.append("价格低于策略下限")
    if volume < _finite(policy.get("min_volume", 1), "最低成交量"):
        reasons.append("成交量不足")
    if amount < _finite(policy.get("min_amount", 1_000_000), "最低成交额"):
        reasons.append("成交额不足")
    if premium > _finite(policy.get("max_premium", 40), "最高转股溢价率"):
        reasons.append("转股溢价率过高")
    if issue_scale < _finite(policy.get("min_remaining_scale", 0), "最低剩余规模"):
        reasons.append("剩余规模不足")
    if not approval or not approval.get("approved"):
        reasons.append("该策略版本/市场状态尚无通过样本外验证的人工批准记录")
    equity = _finite(account.get("equity"), "账户权益", 1)
    cash = _finite(account.get("available_cash"), "可用资金")
    current_exposure = _finite(account.get("exposure_ratio", 0), "当前仓位比例")
    max_exposure = _finite(policy.get("max_total_exposure", 0.5), "总仓位上限")
    max_single = _finite(policy.get("max_single_position", 0.1), "单券仓位上限")
    daily_loss = _finite(account.get("daily_loss_ratio", 0), "当日亏损比例")
    max_daily_loss = _finite(policy.get("max_daily_loss", 0.03), "当日亏损上限")
    if current_exposure >= max_exposure:
        reasons.append("账户总仓位已达上限")
    if daily_loss >= max_daily_loss:
        reasons.append("账户触发当日亏损保护")
    regime_scale = {"bull": 1.0, "sideways": 0.65, "bear": 0.35, "high_risk": 0.0}.get(regime, 0.0)
    score_scale = min(1.0, max(0.0, score))
    remaining_capacity = max(0.0, max_exposure - current_exposure) * equity
    target_amount = min(equity * max_single * regime_scale * score_scale,
                        remaining_capacity, cash)
    quantity = int(target_amount // (price * 10)) * 10
    if quantity <= 0:
        reasons.append("风险预算或可用资金不足以买入最小单位")
    allowed = not reasons
    return {
        "allowed": allowed, "code": code, "as_of": as_of, "quote_age_seconds": round(age, 2),
        "strategy_id": strategy_id, "strategy_version": version, "variant_key": variant,
        "market_regime": regime, "signal_score": score,
        "risk_budget": round(target_amount, 2), "quantity": quantity if allowed else 0,
        "estimated_amount": round(quantity * price, 2) if allowed else 0.0,
        "reasons": reasons,
        "checks": {"quote_fresh": age <= max_age, "volume": volume,
                   "amount": amount, "premium": premium, "remaining_scale": issue_scale,
                   "price_anomaly": bool(snapshot.get("price_anomaly")),
                   "approval": bool(approval and approval.get("approved"))},
        "paper_only": True,
    }


def record_paper_event(event: dict) -> dict:
    """追加模拟交易事件，原始信号/成交/退出不可覆盖。"""
    ensure_schema()
    required = ("event_type", "code", "strategy_id", "strategy_version", "occurred_at", "market_regime")
    missing = [key for key in required if event.get(key) is None]
    if missing:
        raise ValueError("缺少事件字段：" + ",".join(missing))
    event_type = str(event["event_type"])
    if event_type not in ("signal", "entry", "exit", "risk_reject", "no_fill", "risk_warning"):
        raise ValueError("event_type仅支持signal/entry/exit/risk_reject/no_fill/risk_warning")
    event_id = str(event.get("event_id") or uuid.uuid4())
    values = (
        event_id, event_type, str(event["code"]), str(event["strategy_id"]),
        int(event["strategy_version"]), str(event["occurred_at"]),
        str(event["market_regime"]), event.get("signal_score"), event.get("price"),
        event.get("quantity"), event.get("amount"), event.get("pnl"),
        str(event.get("reason", "")), json.dumps(event, ensure_ascii=False, default=str),
    )
    conn = _connect()
    cur = conn.execute("""INSERT OR IGNORE INTO fusion_paper_event
      (event_id,event_type,code,strategy_id,strategy_version,occurred_at,market_regime,
       signal_score,price,quantity,amount,pnl,reason,payload_json)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
    conn.commit()
    return {"event_id": event_id, "event_type": event_type, "persisted": bool(cur.rowcount)}


def record_paper_no_fill(order_id: str, bar_at: str, reason: str) -> dict:
    """记录不可成交原因；同一委托、Bar和原因只记录一次，委托仍保持pending。"""
    ensure_schema()
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("no_fill原因不能为空")
    try:
        stamp = datetime.fromisoformat(str(bar_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("no_fill Bar时间必须是ISO-8601时间戳") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    stamp = stamp.astimezone(timezone.utc)
    conn = _connect()
    order = conn.execute(
        """SELECT code,strategy_id,strategy_version,market_regime
           FROM fusion_paper_order WHERE order_id=? AND status='pending'""",
        (order_id,),
    ).fetchone()
    if not order:
        raise ValueError("待撮合委托不存在或已结束")
    no_fill_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT OR IGNORE INTO fusion_paper_no_fill
           (no_fill_id,order_id,bar_at,reason,created_at) VALUES (?,?,?,?,?)""",
        (no_fill_id,order_id,stamp.isoformat(),reason,now),
    )
    if cur.rowcount:
        event = {
            "event_type": "no_fill", "code": order[0], "strategy_id": order[1],
            "strategy_version": int(order[2]), "occurred_at": stamp.isoformat(),
            "market_regime": order[3], "reason": reason,
            "decision": {"order_id": order_id, "no_fill_id": no_fill_id},
        }
        conn.execute(
            """INSERT INTO fusion_paper_event
               (event_id,event_type,code,strategy_id,strategy_version,occurred_at,
                market_regime,reason,payload_json)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (no_fill_id,"no_fill",order[0],order[1],int(order[2]),stamp.isoformat(),
             order[3],reason,json.dumps(event,ensure_ascii=False,default=str)),
        )
        order_state = conn.execute(
            "SELECT requested_quantity,filled_quantity,status FROM fusion_paper_order WHERE order_id=?",
            (order_id,),
        ).fetchone()
        _record_paper_order_event(
            conn, order_id, "no_fill", stamp.isoformat(), order_state[2],
            int(order_state[0]), int(order_state[1]), reason,
            {"no_fill_id": no_fill_id},
        )
        conn.commit()
        return {"persisted": True, "no_fill_id": no_fill_id, "reason": reason}
    conn.commit()
    return {"persisted": False, "reason": reason, "idempotent_reuse": True}


def _exchange_local_day(value: Any) -> str:
    """把任意 ISO-8601 时间戳统一换算为交易所(Asia/Shanghai)本地日期字符串。

    根因说明：fusion_paper_event.occurred_at 与 fusion_paper_fill.bar_at 多以
    带 "+00:00" 偏移的 UTC ISO 字符串入库，旧实现用 substr(...,1,10) 直接截取
    字符串前缀（即 UTC 日期）与交易所本地日期比较。在北京时间 00:00~08:00
    （UTC 16:00~24:00）时段两者日期不同，当天事件会被误判为非当天，导致
    paper_summary 的 today 统计为 0。本函数先把时间戳解析为带时区的 datetime
    （naive 按 UTC 解释，与本模块其它时间解析口径一致），再经
    store._exchange_local_datetime 换算到 Asia/Shanghai 取日期。
    无法解析的脏数据返回空串，调用方按"不属于今天"处理。
    """
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return store._exchange_local_datetime(stamp).date().isoformat()


def paper_summary(strategy_id: str | None = None) -> dict:
    ensure_schema()
    conn = _connect()
    where, args = (" WHERE strategy_id=?", [strategy_id]) if strategy_id else ("", [])
    rows = conn.execute(
        "SELECT event_type, COUNT(*), COALESCE(SUM(pnl),0) FROM fusion_paper_event"
        + where + " GROUP BY event_type", args).fetchall()
    events = conn.execute(
        "SELECT event_type,code,occurred_at,market_regime,signal_score,price,quantity,amount,pnl,reason,payload_json "
        "FROM fusion_paper_event" + where + " ORDER BY occurred_at DESC LIMIT 500", args).fetchall()
    fields = ("event_type","code","occurred_at","market_regime","signal_score",
              "price","quantity","amount","pnl","reason")
    parsed_events = []
    for row in events:
        item = dict(zip(fields, row[:10]))
        try:
            item["payload"] = json.loads(row[10] or "{}")
        except (TypeError, ValueError):
            item["payload"] = {}
        parsed_events.append(item)
    exchange_date = store._exchange_local_datetime().date().isoformat()
    # 根因修复：不再用 substr(occurred_at,1,10) 做 SQL 日期等值比较——
    # occurred_at 常为 UTC ISO 字符串，其前缀是 UTC 日期，与交易所本地日期
    # 在北京时间 00:00~08:00 时段不一致，会把"今天"的事件漏统计。
    # 改为取出候选行后在 Python 侧用 _exchange_local_day 换算成
    # Asia/Shanghai 本地日期再聚合，保证 today 口径与 exchange_date 一致。
    daily_rows = conn.execute(
        """SELECT event_type, occurred_at, COALESCE(pnl,0)
           FROM fusion_paper_event WHERE (? IS NULL OR strategy_id=?)""",
        (strategy_id, strategy_id),
    ).fetchall()
    daily_counts: dict[str, int] = {}
    daily_realized_sum = 0.0
    for row in daily_rows:
        if _exchange_local_day(row[1]) != exchange_date:
            continue
        event_type = str(row[0])
        daily_counts[event_type] = daily_counts.get(event_type, 0) + 1
        if event_type == "exit":
            daily_realized_sum += float(row[2] or 0)
    daily_realized = round(daily_realized_sum, 2)
    # bar_at 同样以 UTC ISO 字符串入库（apply_paper_fill 已 astimezone(utc)），
    # 与事件表存在相同的时区错位问题，一并按交易所本地日期在 Python 侧聚合。
    fill_rows = conn.execute(
        """SELECT f.bar_at FROM fusion_paper_fill f
           JOIN fusion_paper_order o ON o.order_id=f.order_id
           WHERE (? IS NULL OR o.strategy_id=?)""",
        (strategy_id, strategy_id),
    ).fetchall()
    daily_fills = sum(1 for row in fill_rows
                      if _exchange_local_day(row[0]) == exchange_date)
    log.debug("paper_summary 今日聚合完成: date=%s counts=%s realized_pnl=%s fills=%s",
              exchange_date, daily_counts, daily_realized, daily_fills)
    daily_pending = conn.execute(
        """SELECT COUNT(*) FROM fusion_paper_order
           WHERE status IN ('pending','partial')
           AND (? IS NULL OR strategy_id=?)""",
        (strategy_id, strategy_id),
    ).fetchone()[0]
    open_positions = conn.execute(
        """SELECT COUNT(*) FROM fusion_paper_position WHERE status='open'
           AND (? IS NULL OR strategy_id=?)""",
        (strategy_id, strategy_id),
    ).fetchone()[0]
    return {
        "counts": {r[0]: r[1] for r in rows},
        "pnl_by_event": {r[0]: round(r[2], 4) for r in rows},
        "events": parsed_events,
        "today": {
            "date": exchange_date, "counts": daily_counts,
            "signals": daily_counts.get("signal", 0),
            "entries": daily_counts.get("entry", 0) + daily_counts.get("open", 0),
            "exits": daily_counts.get("exit", 0),
            "risk_rejects": daily_counts.get("risk_reject", 0),
            "no_fills": daily_counts.get("no_fill", 0),
            "realized_pnl": daily_realized, "fills": int(daily_fills),
            "pending_orders": int(daily_pending),
            "open_positions": int(open_positions),
        },
    }


def approval_gate_stats(strategy_id: str) -> dict:
    """统计某策略的模拟交易样本与业绩（审批门禁的输入）。

    口径：以 exit 事件为已平仓交易（pnl 非空），以事件日为样本天数；
    入场事件用于确认确有信号产生（防止 0 笔也放行的空壳验证）。
    """
    ensure_schema()
    conn = _connect()
    rows = conn.execute(
        "SELECT event_type, occurred_at, pnl FROM fusion_paper_event WHERE strategy_id=?",
        (strategy_id,)).fetchall()
    days = {str(r[1])[:10] for r in rows}
    exits = [r for r in rows if r[0] == "exit" and r[2] is not None]
    entries = sum(1 for r in rows if r[0] in ("entry", "open"))
    pnls = [float(r[2]) for r in exits]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "paper_days": len(days),
        "entries": entries,
        "closed_trades": len(exits),
        "win_rate": round(wins / len(exits), 4) if exits else None,
        "avg_pnl": round(sum(pnls) / len(pnls), 4) if pnls else None,
        "total_pnl": round(sum(pnls), 2) if pnls else 0.0,
    }


def approval_gate(strategy_id: str) -> dict:
    """实盘审批门禁（fail-closed）：模拟验证不达标则拒绝批准。

    闭环语义：回测（构建）→ 模拟验证（paper）→ 门禁 → 实盘。
    门禁不替人做决定（批准仍是人工），但把"没验证过/验证很差"的策略
    硬拦在实盘之外；force=True 是留给人工的显式越权通道（记录在 evidence）。
    """
    st = approval_gate_stats(strategy_id)
    fails = []
    if st["paper_days"] < GATE_MIN_DAYS:
        fails.append(f"模拟验证天数不足（{st['paper_days']}/{GATE_MIN_DAYS}）")
    if st["closed_trades"] < GATE_MIN_TRADES:
        fails.append(f"已平仓样本不足（{st['closed_trades']}/{GATE_MIN_TRADES}）")
    if st["closed_trades"] >= GATE_MIN_TRADES:
        if (st["win_rate"] or 0) < GATE_MIN_WINRATE:
            fails.append(f"模拟胜率低于下限（{(st['win_rate'] or 0):.0%} < {GATE_MIN_WINRATE:.0%}）")
        if (st["avg_pnl"] or 0) < GATE_MIN_AVG_PNL:
            fails.append(f"单笔均亏超出下限（{st['avg_pnl']:.4f} < {GATE_MIN_AVG_PNL}）")
    passed = not fails
    return {"passed": passed, "fail_reasons": fails, "stats": st,
            "thresholds": {"min_days": GATE_MIN_DAYS, "min_trades": GATE_MIN_TRADES,
                           "min_winrate": GATE_MIN_WINRATE, "min_avg_pnl": GATE_MIN_AVG_PNL}}


def approve_live_variant(strategy_id: str, version: int, regime: str, variant_key: str,
                         risk_profile: str, evidence: dict, approved: bool,
                         force: bool = False) -> dict:
    """保存人工批准状态；不因回测收益自动批准。

    批准（approved=True）前必须通过 :func:`approval_gate` 模拟业绩门禁；
    force=True 可显式越权（evidence 记录 forced 与当时门禁快照，留痕审计）。
    """
    ensure_schema()
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        raise ValueError("不支持的市场状态")
    if not strategy_id or version < 1 or not variant_key or not risk_profile:
        raise ValueError("策略版本、规律组合和风险画像不能为空")
    gate = None
    if approved:
        gate = approval_gate(strategy_id)
        if not gate["passed"] and not force:
            raise ValueError("实盘门禁未通过：" + "；".join(gate["fail_reasons"])
                             + "（继续模拟验证，或 force=true 显式越权并留痕）")
        if not gate["passed"] and force:
            evidence = dict(evidence or {})
            evidence["forced"] = True
            evidence["gate_snapshot"] = gate
            log.warning("策略 %s 越过实盘门禁强制批准：%s", strategy_id, gate["fail_reasons"])
    now = datetime.now(timezone.utc).isoformat()
    _connect().execute("""INSERT INTO fusion_live_approval
      (strategy_id,strategy_version,regime,variant_key,risk_profile,evidence_json,approved,updated_at)
      VALUES (?,?,?,?,?,?,?,?)
      ON CONFLICT(strategy_id,strategy_version,regime) DO UPDATE SET
      variant_key=excluded.variant_key,risk_profile=excluded.risk_profile,
      evidence_json=excluded.evidence_json,approved=excluded.approved,updated_at=excluded.updated_at""",
      (strategy_id, version, regime, variant_key, risk_profile,
       json.dumps(evidence, ensure_ascii=False, default=str), int(bool(approved)), now))
    _connect().commit()
    out = {"strategy_id": strategy_id, "version": version, "regime": regime,
           "variant_key": variant_key, "risk_profile": risk_profile,
           "approved": bool(approved), "updated_at": now}
    if gate is not None:
        out["gate"] = gate
    return out



def select_approved_variant(strategy_id: str, version: int, regime: str) -> dict | None:
    """按策略版本和当前市场状态选择唯一已批准组合；无批准记录则返回None。"""
    ensure_schema()
    row = _connect().execute(
        "SELECT variant_key,risk_profile,evidence_json,updated_at FROM fusion_live_approval "
        "WHERE strategy_id=? AND strategy_version=? AND regime=? AND approved=1",
        (strategy_id, int(version), regime),
    ).fetchone()
    if not row:
        return None
    return {"variant_key": row[0], "risk_profile": row[1],
            "evidence": json.loads(row[2]), "approved_at": row[3]}


def open_paper_position(strategy_id: str, version: int, code: str, regime: str,
                        variant_key: str, occurred_at: str, price: float,
                        quantity: int, fee: float = 0.0) -> dict:
    """按模拟成交价开仓；同一策略版本同券只允许一个未平仓持仓。"""
    ensure_schema()
    price = _finite(price, "模拟成交价格", 0.01)
    fee = _finite(fee, "入场费用")
    quantity = int(quantity)
    if quantity < 10 or quantity % 10:
        raise ValueError("模拟成交数量必须是10张的整数倍")
    if not strategy_id or version < 1 or not code or not regime or not variant_key:
        raise ValueError("模拟持仓的策略、版本、代码、市场状态和组合不能为空")
    try:
        datetime.fromisoformat(str(occurred_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("模拟入场时间必须是ISO-8601时间戳") from exc
    approved = select_approved_variant(strategy_id, version, regime)
    if not approved or approved["variant_key"] != variant_key:
        raise ValueError("该市场状态下的规律组合未获批准，禁止模拟开仓")
    conn = _connect()
    exists = conn.execute(
        """SELECT position_id FROM fusion_paper_position
           WHERE strategy_id=? AND strategy_version=? AND code=? AND status='open'""",
        (strategy_id, int(version), code),
    ).fetchone()
    if exists:
        raise ValueError("该策略版本下该转债已有未平仓模拟持仓")
    position_id = uuid.uuid4().hex
    conn.execute("""INSERT INTO fusion_paper_position
      (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
       entry_at,entry_price,quantity,entry_fee,status)
      VALUES (?,?,?,?,?,?,?,?,?,?, 'open')""",
      (position_id, strategy_id, version, code, regime, variant_key,
       occurred_at, price, quantity, fee))
    conn.commit()
    record_paper_event({
        "event_type": "entry", "code": code, "strategy_id": strategy_id,
        "strategy_version": version, "occurred_at": occurred_at,
        "market_regime": regime, "price": price, "quantity": quantity,
        "amount": price * quantity, "reason": "模拟撮合入场",
        "position_id": position_id, "fee": fee, "variant_key": variant_key,
    })
    return {"position_id": position_id, "status": "open", "quantity": quantity,
            "entry_price": price, "entry_fee": fee}


def close_paper_position(position_id: str, occurred_at: str, price: float,
                         fee: float = 0.0, reason: str = "策略退出") -> dict:
    """平仓并按费用后口径计算已实现盈亏。"""
    ensure_schema()
    price = _finite(price, "模拟退出价格", 0.01)
    fee = _finite(fee, "退出费用")
    conn = _connect()
    row = conn.execute(
        "SELECT strategy_id,strategy_version,code,market_regime,entry_price,quantity,entry_fee,"
        "exit_fee,realized_pnl,exit_quantity,exit_price "
        "FROM fusion_paper_position WHERE position_id=? AND status='open'",
        (position_id,),
    ).fetchone()
    if not row:
        raise ValueError("模拟持仓不存在或已经平仓")
    (strategy_id,version,code,regime,entry_price,quantity,entry_fee,
     old_exit_fee,old_realized,old_exit_qty,old_exit_price) = row
    pnl_delta = (price - float(entry_price)) * int(quantity) - float(entry_fee) - fee
    pnl = float(old_realized or 0) + pnl_delta
    total_exit_quantity = int(old_exit_qty or 0) + int(quantity)
    average_exit_price = (
        float(old_exit_price or 0) * int(old_exit_qty or 0) + price * int(quantity)
    ) / total_exit_quantity
    total_exit_fee = float(old_exit_fee or 0) + fee
    changed = conn.execute("""UPDATE fusion_paper_position
      SET status='closed',exit_at=?,exit_price=?,exit_fee=?,realized_pnl=?,exit_quantity=?
      WHERE position_id=? AND status='open'""",
      (occurred_at, average_exit_price, total_exit_fee, pnl, total_exit_quantity,
       position_id)).rowcount
    if changed != 1:
        raise ValueError("模拟持仓状态已变化，请刷新后重试")
    conn.commit()
    record_paper_event({
        "event_type": "exit", "code": code, "strategy_id": strategy_id,
        "strategy_version": version, "occurred_at": occurred_at,
        "market_regime": regime, "price": price, "quantity": quantity,
        "amount": price * quantity, "pnl": pnl_delta, "cumulative_pnl": pnl, "reason": reason,
        "position_id": position_id, "fee": fee,
    })
    return {"position_id": position_id, "status": "closed",
            "realized_pnl": round(pnl, 2), "entry_price": entry_price,
            "exit_price": round(average_exit_price, 6), "quantity": quantity}


def expire_pending_paper_orders(now: datetime | None = None) -> dict:
    """统一过期未完成委托并追加过期事件；已成交部分仍保留。"""
    ensure_schema()
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    stamp_text = stamp.astimezone(timezone.utc).isoformat()
    conn = _connect()
    expired = conn.execute(
        """SELECT order_id,requested_quantity,filled_quantity
           FROM fusion_paper_order WHERE status='pending' AND expires_at<?""",
        (stamp_text,),
    ).fetchall()
    changed = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in expired:
            order_id, requested, filled = str(row[0]), int(row[1]), int(row[2])
            cur = conn.execute(
                """UPDATE fusion_paper_order SET status='expired',updated_at=?
                   WHERE order_id=? AND status='pending'""",
                (stamp_text, order_id),
            )
            if cur.rowcount:
                _record_paper_order_event(
                    conn, order_id, "expired", stamp_text, "expired",
                    requested, filled, "模拟委托超过有效期",
                    {"expired_remaining_quantity": max(0, requested-filled)},
                )
                changed += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"expired_count": changed}


def cancel_paper_order(order_id: str, reason: str = "用户取消模拟委托") -> dict:
    """取消尚未结束的策略模拟委托；已成交部分保留为持仓，不回滚历史成交。"""
    ensure_schema()
    conn = _connect()
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT requested_quantity,filled_quantity,status
               FROM fusion_paper_order WHERE order_id=?""", (str(order_id),)
        ).fetchone()
        if not row:
            raise ValueError("模拟委托不存在")
        requested, filled, status = int(row[0]), int(row[1]), str(row[2])
        if status != "pending":
            raise ValueError(f"委托当前状态为{status}，不能取消")
        conn.execute(
            "UPDATE fusion_paper_order SET status='cancelled',updated_at=? WHERE order_id=? AND status='pending'",
            (now, str(order_id)),
        )
        _record_paper_order_event(
            conn, str(order_id), "cancelled", now, "cancelled", requested, filled,
            str(reason or "用户取消模拟委托"),
            {"cancelled_remaining_quantity": max(0, requested-filled)},
        )
        conn.commit()
        return {"order_id": str(order_id), "status": "cancelled",
                "filled_quantity": filled, "remaining_quantity": max(0, requested-filled)}
    except Exception:
        conn.rollback()
        raise


def get_paper_order_trace(order_id: str) -> dict:
    """返回单笔模拟委托的统一追踪视图：订单、生命周期、成交、未成交、持仓和关联决策事件。"""
    ensure_schema()
    conn = _connect()
    order_row = conn.execute(
        """SELECT order_id,strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,status,
                  position_id,side,created_at,updated_at
           FROM fusion_paper_order WHERE order_id=?""",
        (str(order_id),),
    ).fetchone()
    if not order_row:
        raise ValueError("模拟委托不存在")
    order_fields = ("order_id","strategy_id","strategy_version","code","market_regime",
                    "variant_key","signal_at","expires_at","requested_quantity",
                    "filled_quantity","status","position_id","side","created_at","updated_at")
    order = dict(zip(order_fields, order_row))
    fills = conn.execute(
        """SELECT fill_id,bar_at,price,quantity,fee,slippage,created_at
           FROM fusion_paper_fill WHERE order_id=? ORDER BY rowid""",
        (str(order_id),),
    ).fetchall()
    no_fills = conn.execute(
        """SELECT no_fill_id,bar_at,reason,created_at
           FROM fusion_paper_no_fill WHERE order_id=? ORDER BY rowid""",
        (str(order_id),),
    ).fetchall()
    position = None
    if order.get("position_id"):
        row = conn.execute(
            """SELECT position_id,code,entry_at,entry_price,quantity,status,
                      exit_at,exit_price,exit_quantity,realized_pnl
               FROM fusion_paper_position WHERE position_id=?""",
            (order["position_id"],),
        ).fetchone()
        if row:
            position = dict(zip(("position_id","code","entry_at","entry_price","quantity",
                                 "status","exit_at","exit_price","exit_quantity","realized_pnl"), row))
    related_rows = conn.execute(
        """SELECT event_id,event_type,occurred_at,reason,payload_json
           FROM fusion_paper_event
           WHERE strategy_id=? AND strategy_version=? AND code=?
             AND payload_json LIKE ?
           ORDER BY occurred_at,event_id LIMIT 100""",
        (order["strategy_id"], int(order["strategy_version"]), order["code"],
         f"%{str(order_id)}%"),
    ).fetchall()
    related_events = []
    for row in related_rows:
        try:
            payload = json.loads(row[4] or "{}")
        except (TypeError, ValueError):
            payload = {}
        related_events.append({
            "event_id": row[0], "event_type": row[1], "occurred_at": row[2],
            "reason": row[3], "payload": payload,
        })
    lifecycle_events = list_paper_order_events(str(order_id))["events"]
    fill_items = [dict(zip(("fill_id","bar_at","price","quantity","fee","slippage","created_at"), row))
                  for row in fills]
    no_fill_items = [dict(zip(("no_fill_id","bar_at","reason","created_at"), row))
                     for row in no_fills]
    created_event_present = any(item["event_type"] == "created" for item in lifecycle_events)
    fill_quantity_matches = sum(int(item["quantity"]) for item in fill_items) == int(order["filled_quantity"])
    audit_checks = {
        "created_event_present": created_event_present,
        "fill_quantity_matches": fill_quantity_matches,
        "position_linked": bool(position) if order.get("position_id") else order["side"] == "BUY" and int(order["filled_quantity"]) == 0,
    }
    return {
        "order": order,
        "lifecycle_events": lifecycle_events,
        "fills": fill_items,
        "no_fills": no_fill_items,
        "position": position,
        "related_decision_events": related_events,
        "audit_checks": audit_checks,
        "audit_complete": all(audit_checks.values()),
    }


def list_paper_order_events(order_id: str, limit: int = 200) -> dict:
    """查询单笔模拟委托从创建、未成交、部分成交到结束的完整事件序列。"""
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    rows = _connect().execute(
        """SELECT event_id,order_id,event_type,occurred_at,status,requested_quantity,
                  filled_quantity,remaining_quantity,reason,payload_json
           FROM fusion_paper_order_event WHERE order_id=?
           ORDER BY rowid LIMIT ?""",
        (str(order_id), limit),
    ).fetchall()
    fields = ("event_id","order_id","event_type","occurred_at","status",
              "requested_quantity","filled_quantity","remaining_quantity","reason","payload_json")
    result = []
    for row in rows:
        item = dict(zip(fields, row))
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except (TypeError, ValueError):
            item["payload"] = {}
        result.append(item)
    return {"events": result}


def list_paper_orders(strategy_id: str | None = None, limit: int = 200) -> dict:
    """查询模拟委托生命周期，供模拟操盘台展示待成交、部分成交、完成和过期委托。"""
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    sql = (
        "SELECT order_id,strategy_id,strategy_version,code,market_regime,variant_key,"
        "side,signal_at,expires_at,requested_quantity,filled_quantity,status,position_id,"
        "created_at,updated_at FROM fusion_paper_order"
    )
    args: list = []
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args.append(strategy_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    rows = _connect().execute(sql, args).fetchall()
    fields = (
        "order_id","strategy_id","strategy_version","code","market_regime","variant_key",
        "side","signal_at","expires_at","requested_quantity","filled_quantity","status",
        "position_id","created_at","updated_at"
    )
    return {"orders": [dict(zip(fields, row)) for row in rows]}


def list_paper_positions(strategy_id: str | None = None) -> dict:
    ensure_schema()
    sql = ("SELECT position_id,strategy_id,strategy_version,code,market_regime,variant_key,"
           "entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,exit_fee,realized_pnl,exit_quantity "
           "FROM fusion_paper_position")
    args = ()
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args = (strategy_id,)
    sql += " ORDER BY entry_at DESC LIMIT 500"
    rows = _connect().execute(sql, args).fetchall()
    fields = ("position_id","strategy_id","strategy_version","code","market_regime","variant_key",
              "entry_at","entry_price","quantity","entry_fee","status","exit_at","exit_price",
              "exit_fee","realized_pnl","exit_quantity")
    positions = []
    try:
        from . import paper_methods
        method_configs = {
            (str(item["strategy_id"]), int(item["strategy_version"])): item
            for item in paper_methods.list_methods().get("methods", [])
        }
    except Exception:
        method_configs = {}
    now_local = datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    for row in rows:
        item = dict(zip(fields, row))
        total_quantity = max(0, int(item["quantity"] or 0))
        # position.quantity 是当前剩余数量；exit_quantity 是历史累计退出量。
        remaining_quantity = total_quantity
        item["remaining_quantity"] = remaining_quantity
        item.update({"last_price": None, "unrealized_pnl": None,
                     "unrealized_return_pct": None, "quote_at": None,
                     "quote_stale": True, "quote_source": "unavailable"})
        if item["status"] == "open":
            try:
                quote = store.load_minute_page("bond", str(item["code"]), "1", limit=1)
                if quote is not None and not quote.empty:
                    latest = quote.iloc[-1]
                    stamp = pd.Timestamp(latest["datetime"])
                    if stamp.tzinfo is not None:
                        stamp = stamp.tz_convert(ZoneInfo("Asia/Shanghai")).tz_localize(None)
                    price = float(latest["close"])
                    if price > 0:
                        age_minutes = max(0.0, (now_local - stamp.to_pydatetime()).total_seconds() / 60)
                        quantity = remaining_quantity
                        cost = float(item["entry_price"])
                        entry_fee_remaining = float(item["entry_fee"] or 0)
                        unrealized_pnl = (price-cost)*quantity-entry_fee_remaining
                        cost_basis = cost*quantity+entry_fee_remaining
                        item.update({
                            "last_price": price, "quote_at": stamp.isoformat(),
                            "quote_stale": age_minutes > 30,
                            "quote_age_minutes": round(age_minutes, 1),
                            "quote_source": "local_1m_bar",
                            "unrealized_pnl": round(unrealized_pnl, 4),
                            "unrealized_return_pct": round(unrealized_pnl/cost_basis*100, 4) if cost_basis > 0 else None,
                        })
            except Exception:
                # 行情不可用不能伪造现价或把未实现盈亏当成0。
                pass
        if item["status"] == "open":
            try:
                definition = store.get_fusion_strategy(
                    str(item["strategy_id"]), int(item["strategy_version"])
                ) or {}
                config = definition.get("config") or definition.get("strategy_config") or {}
                execution = definition.get("execution") or {}
                risk = definition.get("risk") or {}
                method_config = method_configs.get(
                    (str(item["strategy_id"]), int(item["strategy_version"])), {}
                )
                stop_loss = method_config.get(
                    "stop_loss_pct", execution.get("stop_loss_pct", risk.get("stop_loss_pct"))
                )
                take_profit = execution.get("take_profit_pct", risk.get("take_profit_pct"))
                stop_loss = float(stop_loss) if stop_loss is not None else None
                take_profit = float(take_profit) if take_profit is not None else None
                if stop_loss is not None and 1 < stop_loss <= 50:
                    stop_loss /= 100.0
                if take_profit is not None and 1 < take_profit <= 100:
                    take_profit /= 100.0
                entry = float(item["entry_price"])
                pnl_pct = item.get("unrealized_return_pct")
                item["stop_loss_price"] = round(entry * (1-stop_loss), 4) if stop_loss and 0 < stop_loss <= 0.5 else None
                item["take_profit_price"] = round(entry * (1+take_profit), 4) if take_profit and 0 < take_profit <= 1 else None
                if item.get("quote_stale") or item.get("last_price") is None:
                    item["risk_level"] = "quote_unavailable"
                    item["risk_message"] = "行情缺失或超过30分钟未更新，暂停依据现价判断风险"
                elif stop_loss and pnl_pct is not None and float(pnl_pct) <= -stop_loss*100:
                    item["risk_level"] = "stop_triggered"
                    item["risk_message"] = "浮亏已达到策略止损阈值"
                elif stop_loss and pnl_pct is not None and float(pnl_pct) <= -stop_loss*75:
                    item["risk_level"] = "near_stop"
                    item["risk_message"] = "浮亏已接近策略止损阈值"
                elif take_profit and pnl_pct is not None and float(pnl_pct) >= take_profit*100:
                    item["risk_level"] = "take_profit_triggered"
                    item["risk_message"] = "浮盈已达到策略止盈阈值"
                else:
                    item["risk_level"] = "normal"
                    item["risk_message"] = "持仓风险处于策略阈值范围内"
            except Exception as exc:
                item["risk_level"] = "risk_config_unavailable"
                item["risk_message"] = f"风险配置读取失败：{str(exc)[:160]}"
        positions.append(item)
    return {"positions": positions}


def enqueue_paper_order(strategy_id: str, version: int, code: str, regime: str,
                        variant_key: str, signal_at: str, expires_at: str,
                        quantity: int, position_id: str | None = None) -> dict:
    """创建待撮合模拟委托；有效成交 bar 必须严格晚于信号 bar。"""
    ensure_schema()
    quantity = int(quantity)
    if quantity < 10 or quantity % 10:
        raise ValueError("委托数量必须是10张的整数倍")
    try:
        signal_ts = datetime.fromisoformat(str(signal_at).replace("Z", "+00:00"))
        expiry_ts = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("信号和失效时间必须是ISO-8601时间戳") from exc
    if signal_ts.tzinfo is None:
        signal_ts = signal_ts.replace(tzinfo=timezone.utc)
    if expiry_ts.tzinfo is None:
        expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
    # 数据库存储统一UTC ISO字符串，确保SQLite字典序过期比较与真实时间一致。
    signal_ts = signal_ts.astimezone(timezone.utc)
    expiry_ts = expiry_ts.astimezone(timezone.utc)
    if expiry_ts <= signal_ts:
        raise ValueError("委托失效时间必须晚于信号时间")
    now_utc = datetime.now(timezone.utc)
    if expiry_ts <= now_utc:
        raise ValueError("委托有效期已过，禁止创建已失效委托")
    if signal_ts > now_utc + pd.Timedelta(seconds=5):
        raise ValueError("信号时间来自未来，禁止创建模拟委托")
    approval = select_approved_variant(strategy_id, version, regime)
    if not approval or approval["variant_key"] != variant_key:
        raise ValueError("该市场状态下的规律组合未获批准，禁止创建模拟委托")
    now = datetime.now(timezone.utc).isoformat()
    order_id = uuid.uuid4().hex
    signal_key = hashlib.sha256("\\0".join((
        strategy_id, str(int(version)), code, regime, variant_key,
        str(position_id or ""), signal_ts.isoformat()
    )).encode("utf-8")).hexdigest()
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO fusion_paper_order
            (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
             signal_at,expires_at,requested_quantity,signal_key,position_id,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (order_id,strategy_id,int(version),code,regime,variant_key,
             signal_ts.isoformat(),expiry_ts.isoformat(),quantity,signal_key,position_id,now,now))
        _record_paper_order_event(
            conn, order_id, "created", now, "pending", quantity, 0,
            "策略信号生成模拟委托",
            {"strategy_id": strategy_id, "strategy_version": int(version),
             "code": code, "market_regime": regime, "variant_key": variant_key,
             "signal_at": signal_ts.isoformat(), "expires_at": expiry_ts.isoformat(),
             "position_id": position_id},
        )
        conn.commit()
        created = True
    except sqlite3.IntegrityError:
        conn.rollback()
        existing = conn.execute(
            """SELECT order_id,status,requested_quantity,filled_quantity
               FROM fusion_paper_order WHERE signal_key=?""", (signal_key,)
        ).fetchone()
        if not existing:
            raise
        order_id, status, requested_quantity, filled_quantity = existing
        return {"order_id": order_id, "status": status,
                "requested_quantity": int(requested_quantity),
                "filled_quantity": int(filled_quantity), "idempotent_reuse": True}
    return {"order_id": order_id, "status": "pending",
            "requested_quantity": quantity, "filled_quantity": 0,
            "idempotent_reuse": not created}


def enqueue_paper_exit_order(position_id: str, signal_at: str,
                               expires_at: str, quantity: int | None = None,
                               reason: str = "持仓退出") -> dict:
    """为已有模拟持仓创建卖出委托；同一持仓同一信号时刻幂等。"""
    ensure_schema()
    conn = _connect()
    pos = conn.execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,quantity,exit_quantity
           FROM fusion_paper_position WHERE position_id=? AND status='open'""",
        (position_id,),
    ).fetchone()
    if not pos:
        raise ValueError("模拟持仓不存在或已经平仓")
    strategy_id, version, code, regime, variant_key, open_quantity, exited_quantity = pos
    try:
        signal_ts = datetime.fromisoformat(str(signal_at).replace("Z", "+00:00"))
        expiry_ts = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("卖出信号和失效时间必须是ISO-8601时间戳") from exc
    if signal_ts.tzinfo is None:
        signal_ts = signal_ts.replace(tzinfo=timezone.utc)
    if expiry_ts.tzinfo is None:
        expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
    signal_ts = signal_ts.astimezone(timezone.utc)
    expiry_ts = expiry_ts.astimezone(timezone.utc)
    if expiry_ts <= signal_ts:
        raise ValueError("卖出委托失效时间必须晚于信号时间")
    now_utc = datetime.now(timezone.utc)
    if expiry_ts <= now_utc:
        raise ValueError("卖出委托有效期已过，禁止创建已失效委托")
    if signal_ts > now_utc + pd.Timedelta(seconds=5):
        raise ValueError("卖出信号时间来自未来，禁止创建模拟委托")
    # 退出已有持仓不受新开仓批准门禁限制；撤销批准只能阻止新增买入，不能锁死退出通道。
    signal_key = hashlib.sha256("\\0".join((
        "SELL", position_id, signal_ts.isoformat(), reason
    )).encode("utf-8")).hexdigest()
    existing = conn.execute(
        "SELECT order_id,status,requested_quantity,filled_quantity FROM fusion_paper_order WHERE signal_key=?",
        (signal_key,),
    ).fetchone()
    if existing:
        return {"order_id":existing[0],"position_id":position_id,"side":"SELL",
                "status":existing[1],"requested_quantity":int(existing[2]),
                "filled_quantity":int(existing[3]),"idempotent_reuse":True}
    pending_sell = conn.execute(
        """SELECT COALESCE(SUM(requested_quantity-filled_quantity),0)
           FROM fusion_paper_order WHERE position_id=? AND side='SELL' AND status='pending'""",
        (position_id,),
    ).fetchone()[0]
    # position.quantity 在部分退出时已被更新为剩余数量；exit_quantity 仅作累计审计，不可再次扣减。
    remaining_position = max(0, int(open_quantity))
    available_to_reserve = remaining_position - int(pending_sell or 0)
    qty = int(available_to_reserve if quantity is None else quantity)
    if qty < 10 or qty % 10 or qty > available_to_reserve:
        raise ValueError("卖出数量必须是10张整数倍且不能超过未被其他卖出委托占用的持仓")
    now = datetime.now(timezone.utc).isoformat()
    order_id = uuid.uuid4().hex
    try:
        conn.execute(
            """INSERT INTO fusion_paper_order
               (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
                signal_at,expires_at,requested_quantity,position_id,signal_key,side,
                created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (order_id,strategy_id,int(version),code,regime,variant_key,
             signal_ts.isoformat(),expiry_ts.isoformat(),qty,position_id,signal_key,
             "SELL",now,now),
        )
        event_id = uuid.uuid4().hex
        event = {"event_type":"signal","code":code,"strategy_id":strategy_id,
                 "strategy_version":int(version),"occurred_at":signal_ts.isoformat(),
                 "market_regime":regime,"reason":reason,"position_id":position_id,
                 "order_id":order_id,"side":"SELL","quantity":qty,"variant_key":variant_key}
        _record_paper_order_event(
            conn, order_id, "created", now, "pending", qty, 0, reason,
            {"strategy_id": strategy_id, "strategy_version": int(version),
             "code": code, "side": "SELL", "position_id": position_id,
             "market_regime": regime, "variant_key": variant_key,
             "signal_at": signal_ts.isoformat(), "expires_at": expiry_ts.isoformat()},
        )
        conn.execute(
            """INSERT INTO fusion_paper_event
               (event_id,event_type,code,strategy_id,strategy_version,occurred_at,
                market_regime,quantity,reason,payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (event_id,"signal",code,strategy_id,int(version),signal_ts.isoformat(),
             regime,qty,reason,json.dumps(event,ensure_ascii=False)),
        )
        conn.commit()
        return {"order_id": order_id, "position_id": position_id, "side": "SELL",
                "status": "pending", "requested_quantity": qty, "reason": reason}
    except sqlite3.IntegrityError:
        conn.rollback()
        existing = conn.execute(
            "SELECT order_id,status,requested_quantity,filled_quantity FROM fusion_paper_order WHERE signal_key=?",
            (signal_key,),
        ).fetchone()
        if not existing:
            raise
        return {"order_id": existing[0], "status": existing[1],
                "requested_quantity": int(existing[2]), "filled_quantity": int(existing[3]),
                "idempotent_reuse": True}


def apply_paper_exit_fill(order_id: str, bar_at: str, price: float, quantity: int,
                          fee: float = 0.0, slippage: float = 0.0,
                          volume_metadata: dict | None = None, bar_volume: float | None = None,
                          max_participation: float = 0.05, bar_period: str = "1") -> dict:
    """登记卖出部分成交，按比例释放买入成本/费用并累计已实现盈亏。"""
    ensure_schema()
    price = _finite(price, "模拟卖出价格", 0.01)
    fee = _finite(fee, "卖出费用")
    slippage = _finite(slippage, "滑点", 0.0)
    if slippage > 0.2:
        raise ValueError("滑点比例不能超过20%")
    quantity = int(quantity)
    if quantity < 10 or quantity % 10:
        raise ValueError("卖出成交数量必须是10张的整数倍")
    volume_check = store.validate_minute_volume_metadata(volume_metadata, bar_period)
    if not volume_check["trusted"]:
        raise ValueError(f"成交量口径不可信，禁止撮合：{volume_check['reason']}")
    bar_volume = _finite(bar_volume, "单根Bar成交量")
    max_participation = _finite(max_participation, "最大成交量参与率", 0.0001)
    if max_participation > 0.2:
        raise ValueError("最大成交量参与率不能超过20%")
    max_qty = int(bar_volume * max_participation) * 10
    quantity = min(quantity, max_qty) // 10 * 10
    if quantity < 10:
        raise ValueError("单根Bar参与率限制后不足1手，no_fill")
    try:
        bar_ts = datetime.fromisoformat(str(bar_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("卖出成交Bar时间必须是ISO-8601时间戳") from exc
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.replace(tzinfo=timezone.utc)
    bar_ts = bar_ts.astimezone(timezone.utc)
    conn = _connect()
    order = conn.execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,status,position_id,side
           FROM fusion_paper_order WHERE order_id=?""", (order_id,)
    ).fetchone()
    if not order or order[11] != "SELL":
        raise ValueError("卖出委托不存在")
    (strategy_id,version,code,regime,variant_key,signal_at,expires_at,
     requested,filled,status,position_id,side) = order
    signal_ts = datetime.fromisoformat(signal_at)
    expiry_ts = datetime.fromisoformat(expires_at)
    if signal_ts.tzinfo is None:
        signal_ts = signal_ts.replace(tzinfo=timezone.utc)
    if expiry_ts.tzinfo is None:
        expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
    if bar_ts <= signal_ts or bar_ts > expiry_ts:
        raise ValueError("卖出成交Bar必须晚于信号且不超过委托有效期")
    if status != "pending":
        raise ValueError("卖出委托已完成或已结束")
    remaining = int(requested) - int(filled)
    if quantity > remaining:
        raise ValueError("卖出成交超过委托剩余数量")
    last_fill = conn.execute(
        "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?", (order_id,)
    ).fetchone()[0]
    if last_fill and bar_ts <= datetime.fromisoformat(last_fill):
        raise ValueError("卖出成交Bar必须晚于上一笔成交Bar")
    # 卖出是降低风险的退出动作，不应因策略审批撤销而被阻断。
    pos = conn.execute(
        """SELECT entry_price,quantity,entry_fee,exit_fee,realized_pnl,exit_quantity,exit_price
           FROM fusion_paper_position WHERE position_id=? AND status='open'""",
        (position_id,),
    ).fetchone()
    if not pos:
        raise ValueError("卖出关联持仓不存在或已经平仓")
    entry_price, open_qty, entry_fee, old_exit_fee, old_realized, old_exit_qty, old_exit_price = (
        float(pos[0]),int(pos[1]),float(pos[2]),float(pos[3] or 0),float(pos[4] or 0),
        int(pos[5] or 0),float(pos[6] or 0))
    if quantity > open_qty:
        raise ValueError("卖出数量超过当前持仓")
    effective_price = price * (1 - slippage)
    allocated_entry_fee = entry_fee * quantity / open_qty
    pnl = (effective_price-entry_price)*quantity - allocated_entry_fee - fee
    remaining_position = open_qty - quantity
    remaining_entry_fee = entry_fee - allocated_entry_fee
    total_exit_quantity = old_exit_qty + quantity
    average_exit_price = (
        old_exit_price * old_exit_qty + effective_price * quantity
    ) / total_exit_quantity
    total_filled = int(filled) + quantity
    order_status = "filled" if total_filled == int(requested) else "pending"
    now = datetime.now(timezone.utc).isoformat()
    fill_id = uuid.uuid4().hex
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Serialize competing sell fills and re-read both order and position
        # after the write lock. Otherwise concurrent partial exits can each
        # allocate against the same stale position quantity and overwrite PnL.
        locked_order = conn.execute(
            """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                      signal_at,expires_at,requested_quantity,filled_quantity,status,
                      position_id,side
               FROM fusion_paper_order WHERE order_id=?""",
            (order_id,),
        ).fetchone()
        if not locked_order or locked_order[11] != "SELL":
            raise ValueError("卖出委托不存在")
        (strategy_id,version,code,regime,variant_key,signal_at,expires_at,
         requested,filled,status,position_id,side) = locked_order
        if status != "pending":
            raise ValueError("卖出委托已完成或已结束")
        signal_ts = datetime.fromisoformat(signal_at)
        expiry_ts = datetime.fromisoformat(expires_at)
        if signal_ts.tzinfo is None:
            signal_ts = signal_ts.replace(tzinfo=timezone.utc)
        if expiry_ts.tzinfo is None:
            expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
        if bar_ts <= signal_ts or bar_ts > expiry_ts:
            raise ValueError("卖出成交Bar必须晚于信号且不超过委托有效期")
        remaining = int(requested) - int(filled)
        if quantity > remaining:
            raise ValueError("卖出成交超过委托剩余数量")
        last_fill = conn.execute(
            "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?", (order_id,)
        ).fetchone()[0]
        if last_fill and bar_ts <= datetime.fromisoformat(last_fill):
            raise ValueError("卖出成交Bar必须晚于上一笔成交Bar")
        pos = conn.execute(
            """SELECT entry_price,quantity,entry_fee,exit_fee,realized_pnl,
                      exit_quantity,exit_price
               FROM fusion_paper_position WHERE position_id=? AND status='open'""",
            (position_id,),
        ).fetchone()
        if not pos:
            raise ValueError("卖出关联持仓不存在或已经平仓")
        entry_price, open_qty, entry_fee, old_exit_fee, old_realized, old_exit_qty, old_exit_price = (
            float(pos[0]),int(pos[1]),float(pos[2]),float(pos[3] or 0),float(pos[4] or 0),
            int(pos[5] or 0),float(pos[6] or 0))
        if quantity > open_qty:
            raise ValueError("卖出数量超过当前持仓")
        effective_price = price * (1 - slippage)
        allocated_entry_fee = entry_fee * quantity / open_qty
        pnl = (effective_price-entry_price)*quantity - allocated_entry_fee - fee
        remaining_position = open_qty - quantity
        remaining_entry_fee = entry_fee - allocated_entry_fee
        total_exit_quantity = old_exit_qty + quantity
        average_exit_price = (
            old_exit_price * old_exit_qty + effective_price * quantity
        ) / total_exit_quantity
        total_filled = int(filled) + quantity
        order_status = "filled" if total_filled == int(requested) else "pending"
        conn.execute(
            """INSERT INTO fusion_paper_fill
               (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (fill_id,order_id,bar_ts.isoformat(),price,quantity,fee,slippage,now),
        )
        conn.execute(
            """UPDATE fusion_paper_position SET quantity=?,entry_fee=?,exit_quantity=exit_quantity+?,
               exit_fee=?,realized_pnl=?,status=?,exit_at=?,exit_price=?
               WHERE position_id=? AND status='open'""",
            (remaining_position,remaining_entry_fee,int(quantity),old_exit_fee+fee,
             old_realized+pnl,"closed" if remaining_position == 0 else "open",
             bar_ts.isoformat() if remaining_position == 0 else None,
             average_exit_price,position_id),
        )
        conn.execute(
            """UPDATE fusion_paper_order SET filled_quantity=?,status=?,updated_at=?
               WHERE order_id=?""", (total_filled,order_status,now,order_id)
        )
        _record_paper_order_event(
            conn, order_id, "partial_fill" if order_status == "pending" else "filled",
            bar_ts.isoformat(), order_status, int(requested), total_filled,
            "模拟卖出部分成交" if order_status == "pending" else "模拟卖出全部成交",
            {"fill_id": fill_id, "position_id": position_id, "price": effective_price,
             "quantity": quantity, "fee": fee, "slippage": slippage},
        )
        event = {
            "event_type":"exit","code":code,"strategy_id":strategy_id,
            "strategy_version":int(version),"occurred_at":bar_ts.isoformat(),
            "market_regime":regime,"price":effective_price,"quantity":quantity,
            "amount":effective_price*quantity,"pnl":pnl,"reason":"模拟卖出撮合",
            "position_id":position_id,"order_id":order_id,"fill_id":fill_id,
            "allocated_entry_fee":allocated_entry_fee,"exit_fee":fee,
        }
        conn.execute(
            """INSERT INTO fusion_paper_event
               (event_id,event_type,code,strategy_id,strategy_version,occurred_at,
                market_regime,price,quantity,amount,pnl,reason,payload_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex,"exit",code,strategy_id,int(version),bar_ts.isoformat(),
             regime,effective_price,quantity,effective_price*quantity,pnl,
             "模拟卖出撮合",json.dumps(event,ensure_ascii=False)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"fill_id":fill_id,"order_id":order_id,"position_id":position_id,
            "status":order_status,"position_status":"closed" if remaining_position == 0 else "open",
            "fill_quantity":quantity,"remaining_order_quantity":int(requested)-total_filled,
            "remaining_position_quantity":remaining_position,"realized_pnl":round(pnl,2),
            "effective_price":round(effective_price,6),"fee":fee}


def apply_paper_fill(order_id: str, bar_at: str, price: float, quantity: int,
                     fee: float = 0.0, slippage: float = 0.0,
                     volume_metadata: dict | None = None, bar_volume: float | None = None,
                     max_participation: float = 0.05, bar_period: str = "1") -> dict:
    """登记部分/全部买入成交，并在同一事务内累计到模拟持仓。

    quantity 由撮合适配器按行情成交量单位、参与率和剩余委托量计算；
    本函数负责因果校验、成交幂等、委托状态和持仓均价/费用汇总。
    必须提供可验证的单根Bar成交量元数据；成交量单位为“手”，转换为10张/手，
    并按最大参与率计算成交上限，禁止调用方绕过成交量口径闸门。
    """
    ensure_schema()
    price = _finite(price, "模拟成交价格", 0.01)
    fee = _finite(fee, "成交费用")
    slippage = _finite(slippage, "滑点", 0.0)
    if slippage > 0.2:
        raise ValueError("滑点比例不能超过20%")
    quantity = int(quantity)
    if quantity < 10 or quantity % 10:
        raise ValueError("成交数量必须是10张的整数倍")
    volume_check = store.validate_minute_volume_metadata(volume_metadata, bar_period)
    if not volume_check["trusted"]:
        raise ValueError(f"成交量口径不可信，禁止撮合：{volume_check['reason']}")
    bar_volume = _finite(bar_volume, "单根Bar成交量")
    max_participation = _finite(max_participation, "最大成交量参与率", 0.0001)
    if max_participation > 0.2:
        raise ValueError("最大成交量参与率不能超过20%")
    # 数据源volume单位为手；1手转债=10张。按整手向下取整，绝不超参与率。
    max_fill_quantity = int(bar_volume * max_participation) * 10
    if max_fill_quantity < 10:
        raise ValueError("单根Bar可参与成交量不足1手，no_fill")
    quantity = min(quantity, max_fill_quantity)
    quantity = quantity // 10 * 10
    if quantity < 10:
        raise ValueError("单根Bar参与率限制后不足1手，no_fill")
    try:
        bar_ts = datetime.fromisoformat(str(bar_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("成交bar时间必须是ISO-8601时间戳") from exc
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.replace(tzinfo=timezone.utc)
    bar_ts = bar_ts.astimezone(timezone.utc)
    conn = _connect()
    row = conn.execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,status,position_id
           FROM fusion_paper_order WHERE order_id=?""", (order_id,)).fetchone()
    if not row:
        raise ValueError("模拟委托不存在")
    (strategy_id, version, code, regime, variant_key, signal_at, expires_at,
     requested, filled_before, status_before, position_id) = row
    side = conn.execute("SELECT side FROM fusion_paper_order WHERE order_id=?", (order_id,)).fetchone()[0]
    if side != "BUY":
        raise ValueError("该委托不是买入委托，请使用卖出成交入口")
    signal_ts = datetime.fromisoformat(signal_at)
    expiry_ts = datetime.fromisoformat(expires_at)
    if signal_ts.tzinfo is None:
        signal_ts = signal_ts.replace(tzinfo=timezone.utc)
    if expiry_ts.tzinfo is None:
        expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
    if bar_ts <= signal_ts:
        raise ValueError("成交bar必须严格晚于信号bar，禁止同bar前视成交")
    if bar_ts > expiry_ts:
        raise ValueError("委托已超过有效期")
    if status_before != "pending":
        raise ValueError("委托已完成或已取消")
    remaining = int(requested) - int(filled_before)
    if quantity > remaining:
        raise ValueError("成交数量超过委托剩余数量")
    last_fill = conn.execute(
        "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?", (order_id,)
    ).fetchone()[0]
    if last_fill:
        last_ts = datetime.fromisoformat(last_fill)
        if last_ts.tzinfo is None:
            last_ts = last_ts.replace(tzinfo=timezone.utc)
        if bar_ts <= last_ts:
            raise ValueError("成交bar必须晚于该委托上一笔成交bar")
    approval = select_approved_variant(strategy_id, int(version), regime)
    if not approval or approval["variant_key"] != variant_key:
        # 已批准状态撤销后，取消尚未成交的买入剩余量并留审计记录，不能让委托长期占用资金。
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """UPDATE fusion_paper_order SET status='cancelled',updated_at=?
               WHERE order_id=? AND status='pending'""",
            (datetime.now(timezone.utc).isoformat(), order_id),
        )
        if cur.rowcount:
            _record_paper_order_event(
                conn, order_id, "approval_revoked", datetime.now(timezone.utc).isoformat(),
                "cancelled", int(requested), int(filled_before),
                "策略审批已撤销，取消未成交买入数量",
                {"remaining_quantity": max(0, int(requested)-int(filled_before))},
            )
        conn.commit()
        raise ValueError("策略批准已撤销或发生变化，禁止继续成交")
    effective_price = price * (1 + slippage)
    fill_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    new_position_id = position_id or uuid.uuid4().hex
    try:
        conn.execute("BEGIN IMMEDIATE")
        # Re-read the order after acquiring the write lock. Pre-transaction
        # validation alone permits two workers to observe the same filled_quantity
        # and overwrite each other's partial-fill totals.
        locked_order = conn.execute(
            """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                      signal_at,expires_at,requested_quantity,filled_quantity,status,
                      position_id,side
               FROM fusion_paper_order WHERE order_id=?""",
            (order_id,),
        ).fetchone()
        if not locked_order:
            raise ValueError("模拟委托不存在")
        (strategy_id, version, code, regime, variant_key, signal_at, expires_at,
         requested, filled_before, status_before, position_id, side) = locked_order
        if side != "BUY":
            raise ValueError("该委托不是买入委托，请使用卖出成交入口")
        if status_before != "pending":
            raise ValueError("委托已完成或已取消")
        signal_ts = datetime.fromisoformat(signal_at)
        expiry_ts = datetime.fromisoformat(expires_at)
        if signal_ts.tzinfo is None:
            signal_ts = signal_ts.replace(tzinfo=timezone.utc)
        if expiry_ts.tzinfo is None:
            expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
        if bar_ts <= signal_ts:
            raise ValueError("成交bar必须严格晚于信号bar，禁止同bar前视成交")
        if bar_ts > expiry_ts:
            raise ValueError("委托已超过有效期")
        remaining = int(requested) - int(filled_before)
        if quantity > remaining:
            raise ValueError("成交数量超过委托剩余数量")
        last_fill = conn.execute(
            "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?", (order_id,)
        ).fetchone()[0]
        if last_fill:
            last_ts = datetime.fromisoformat(last_fill)
            if last_ts.tzinfo is None:
                last_ts = last_ts.replace(tzinfo=timezone.utc)
            if bar_ts <= last_ts:
                raise ValueError("成交bar必须晚于该委托上一笔成交bar")
        locked_approval = conn.execute(
            """SELECT variant_key FROM fusion_live_approval
               WHERE strategy_id=? AND strategy_version=? AND regime=? AND approved=1""",
            (strategy_id, int(version), regime),
        ).fetchone()
        if not locked_approval or locked_approval[0] != variant_key:
            cancelled_at = datetime.now(timezone.utc).isoformat()
            changed = conn.execute(
                """UPDATE fusion_paper_order SET status='cancelled',updated_at=?
                   WHERE order_id=? AND status='pending'""",
                (cancelled_at, order_id),
            )
            if changed.rowcount:
                _record_paper_order_event(
                    conn, order_id, "approval_revoked", cancelled_at, "cancelled",
                    int(requested), int(filled_before),
                    "策略审批已撤销，取消未成交买入数量",
                    {"remaining_quantity": max(0, int(requested)-int(filled_before))},
                )
            conn.commit()
            raise ValueError("策略批准已撤销或发生变化，禁止继续成交")
        new_position_id = position_id or uuid.uuid4().hex
        account_id = f"{strategy_id}@{int(version)}"
        account = conn.execute(
            "SELECT initial_cash,status FROM fusion_paper_account WHERE strategy_id=? AND strategy_version=?",
            (strategy_id, int(version)),
        ).fetchone()
        if not account:
            try:
                configured = conn.execute(
                    """SELECT initial_cash FROM fusion_paper_method_config
                       WHERE strategy_id=? AND strategy_version=?""",
                    (strategy_id, int(version)),
                ).fetchone()
            except sqlite3.OperationalError:
                configured = None
            initial_cash = float(configured[0]) if configured else 100_000.0
            conn.execute(
                """INSERT INTO fusion_paper_account
                   (account_id,strategy_id,strategy_version,initial_cash,status,created_at,updated_at)
                   VALUES (?,?,?,?,'active',?,?)""",
                (account_id, strategy_id, int(version), initial_cash, now, now),
            )
            account_status = "active"
        else:
            initial_cash, account_status = float(account[0]), str(account[1])
        if account_status != "active":
            raise ValueError("独立模拟账户已停用，禁止新增买入成交")
        cash_flows = conn.execute(
            """SELECT o.side,f.price,f.quantity,f.fee,f.slippage
               FROM fusion_paper_fill f JOIN fusion_paper_order o ON o.order_id=f.order_id
               WHERE o.strategy_id=? AND o.strategy_version=?""",
            (strategy_id, int(version)),
        ).fetchall()
        buy_cost = sum(float(r[1]) * int(r[2]) * (1 + float(r[4])) + float(r[3])
                       for r in cash_flows if r[0] == "BUY")
        sell_proceeds = sum(float(r[1]) * int(r[2]) * (1 - float(r[4])) - float(r[3])
                            for r in cash_flows if r[0] == "SELL")
        available_cash = initial_cash - buy_cost + sell_proceeds
        required_cash = effective_price * quantity + fee
        if required_cash > available_cash + 1e-8:
            raise ValueError(
                f"独立模拟账户可用资金不足：可用{available_cash:.2f}，本次需要{required_cash:.2f}"
            )
        conn.execute(
            """INSERT INTO fusion_paper_fill
            (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (fill_id,order_id,bar_ts.isoformat(),price,quantity,fee,slippage,now))
        if position_id:
            pos = conn.execute(
                "SELECT entry_price,quantity,entry_fee FROM fusion_paper_position "
                "WHERE position_id=? AND status='open'", (position_id,)
            ).fetchone()
            if not pos:
                raise ValueError("委托关联的模拟持仓不存在或已平仓")
            old_price, old_qty, old_fee = float(pos[0]), int(pos[1]), float(pos[2])
            total_qty = old_qty + quantity
            average_price = (old_price * old_qty + effective_price * quantity) / total_qty
            conn.execute(
                """UPDATE fusion_paper_position SET entry_price=?,quantity=?,entry_fee=?
                   WHERE position_id=? AND status='open'""",
                (average_price,total_qty,old_fee+fee,position_id))
        else:
            conn.execute(
                """INSERT INTO fusion_paper_position
                (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
                 entry_at,entry_price,quantity,entry_fee,status)
                VALUES (?,?,?,?,?,?,?,?,?,?, 'open')""",
                (new_position_id,strategy_id,int(version),code,regime,variant_key,
                 bar_ts.isoformat(),effective_price,quantity,fee))
        filled = int(filled_before) + quantity
        new_status = "filled" if filled == int(requested) else "pending"
        conn.execute(
            """UPDATE fusion_paper_order
               SET filled_quantity=?,status=?,position_id=?,updated_at=? WHERE order_id=?""",
            (filled,new_status,new_position_id,now,order_id))
        _record_paper_order_event(
            conn, order_id, "partial_fill" if new_status == "pending" else "filled",
            bar_ts.isoformat(), new_status, int(requested), filled,
            "模拟买入部分成交" if new_status == "pending" else "模拟买入全部成交",
            {"fill_id": fill_id, "position_id": new_position_id, "price": effective_price,
             "quantity": quantity, "fee": fee, "slippage": slippage},
        )
        event = {
            "event_type": "entry", "code": code, "strategy_id": strategy_id,
            "strategy_version": int(version), "occurred_at": bar_ts.isoformat(),
            "market_regime": regime, "price": effective_price, "quantity": quantity,
            "amount": effective_price * quantity, "reason": "自动模拟撮合成交",
            "position_id": new_position_id, "fee": fee, "variant_key": variant_key,
            "order_id": order_id, "fill_id": fill_id,
        }
        conn.execute(
            """INSERT INTO fusion_paper_event
            (event_id,event_type,code,strategy_id,strategy_version,occurred_at,market_regime,
             signal_score,price,quantity,amount,pnl,reason,payload_json)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex,"entry",code,strategy_id,int(version),bar_ts.isoformat(),
             regime,None,effective_price,quantity,effective_price*quantity,None,
             "自动模拟撮合成交",json.dumps(event,ensure_ascii=False)))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"fill_id": fill_id, "order_id": order_id, "position_id": new_position_id,
            "status": new_status, "fill_quantity": quantity,
            "filled_quantity": filled, "remaining_quantity": int(requested)-filled,
            "effective_price": round(effective_price, 6), "fee": fee}


def create_manual_paper_account(account_name: str, initial_cash: float = 1_000_000) -> dict:
    """创建独立手动模拟账户；与策略模拟账本完全隔离。"""
    ensure_schema()
    name = str(account_name or "").strip()
    if not name or len(name) > 40:
        raise ValueError("账户名称不能为空且不能超过40个字符")
    cash = _finite(initial_cash, "初始资金", 1000)
    if cash > 100_000_000:
        raise ValueError("初始资金不能超过1亿元")
    now = datetime.now(timezone.utc).isoformat()
    account_id = uuid.uuid4().hex
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO fusion_manual_account
               (account_id,account_name,initial_cash,available_cash,frozen_cash,
                realized_pnl,status,created_at,updated_at)
               VALUES (?,?,?,?,0,0,'active',?,?)""",
            (account_id,name,cash,cash,now,now),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ValueError("模拟账户名称已存在") from exc
    return {"account_id":account_id,"account_name":name,"initial_cash":cash,
            "available_cash":cash,"frozen_cash":0.0,"realized_pnl":0.0,
            "market_value":0.0,"unrealized_pnl":0.0,"equity":cash,
            "status":"active","created_at":now}


def list_manual_paper_accounts() -> dict:
    """列出手动模拟账户及资金/持仓权益快照。"""
    ensure_schema()
    conn = _connect()
    accounts = conn.execute(
        """SELECT account_id,account_name,initial_cash,available_cash,frozen_cash,
                  realized_pnl,status,created_at,updated_at
           FROM fusion_manual_account ORDER BY created_at"""
    ).fetchall()
    result = []
    for row in accounts:
        positions = conn.execute(
            """SELECT code,quantity,average_cost,last_price,entry_fee,realized_pnl
               FROM fusion_manual_position WHERE account_id=? AND quantity>0""",
            (row[0],),
        ).fetchall()
        marked_positions = []
        now_utc = datetime.now(timezone.utc)
        for p in positions:
            code, quantity, average_cost, stored_price, entry_fee, position_realized = p
            mark_price = float(stored_price)
            quote_at = None
            quote_age = None
            quote_source = "last_fill"
            # 优先使用本地1分钟Bar收盘价，缺失时回退15分钟Bar；不请求网络、不伪造行情。
            for period in ("1", "15"):
                try:
                    bars = store.load_minute_page("bond", str(code), period, limit=1)
                    if bars is None or bars.empty:
                        continue
                    latest = bars.iloc[-1]
                    raw_time = latest.get("datetime")
                    quote_time = datetime.fromisoformat(str(raw_time))
                    if quote_time.tzinfo is None:
                        from zoneinfo import ZoneInfo
                        quote_time = quote_time.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                    quote_age = max(0.0, (now_utc - quote_time.astimezone(timezone.utc)).total_seconds())
                    quote_at = quote_time.isoformat()
                    if quote_age <= 30 * 60:
                        candidate = float(latest.get("close"))
                        if math.isfinite(candidate) and candidate > 0:
                            mark_price = candidate
                            quote_source = f"local_{period}m_bar"
                            conn.execute(
                                "UPDATE fusion_manual_position SET last_price=?,updated_at=? WHERE account_id=? AND code=?",
                                (mark_price, now_utc.isoformat(), row[0], code),
                            )
                            break
                    # 1分钟Bar已过期时继续尝试15分钟Bar，选取仍然新鲜的本地行情。
                except Exception:
                    # 单只债券行情异常不应阻断其他账户和持仓的展示。
                    continue
            marked_positions.append({
                "code": code, "quantity": int(quantity), "average_cost": float(average_cost),
                "last_price": mark_price, "entry_fee": float(entry_fee),
                "realized_pnl": round(float(position_realized), 2),
                "quote_at": quote_at, "quote_age_seconds": round(quote_age, 1) if quote_age is not None else None,
                "quote_stale": quote_age is None or quote_age > 30 * 60,
                "quote_source": quote_source,
            })
        # 将新鲜行情估值持久化，确保后续风险预算计算和账户详情读取使用同一权益口径。
        conn.commit()
        market_value = sum(p["quantity"] * p["last_price"] for p in marked_positions)
        unrealized = sum(
            (p["last_price"]-p["average_cost"])*p["quantity"]-p["entry_fee"]
            for p in marked_positions
        )
        result.append({
            "account_id":row[0],"account_name":row[1],"initial_cash":float(row[2]),
            "available_cash":float(row[3]),"frozen_cash":float(row[4]),
            "realized_pnl":round(float(row[5]),2),"status":row[6],
            "market_value":round(market_value,2),"unrealized_pnl":round(unrealized,2),
            "equity":round(float(row[3])+float(row[4])+market_value,2),
            "position_count":len(positions),
            "positions":marked_positions,
            "created_at":row[7],"updated_at":row[8],
        })
    return {"accounts":result}


def get_manual_paper_account(account_id: str) -> dict:
    """读取单个手动模拟账户和明细持仓；不存在时明确报错。"""
    ensure_schema()
    account = next((a for a in list_manual_paper_accounts()["accounts"]
                    if a["account_id"] == str(account_id)), None)
    if not account:
        raise ValueError("手动模拟账户不存在")
    rows = _connect().execute(
        """SELECT position_id,code,quantity,average_cost,last_price,entry_fee,
                  realized_pnl,opened_at,updated_at
           FROM fusion_manual_position WHERE account_id=? AND quantity>0
           ORDER BY updated_at DESC""",
        (account_id,),
    ).fetchall()
    account["positions"] = [
        dict(zip(("position_id","code","quantity","average_cost","last_price",
                  "entry_fee","realized_pnl","opened_at","updated_at"),r))
        for r in rows
    ]
    return account



def list_enabled_approvals_with_method_config() -> list[tuple]:
    """Read approved, enabled strategy versions and their risk configuration."""
    ensure_schema()
    return _connect().execute(
        """SELECT a.strategy_id,a.strategy_version,a.regime,a.variant_key,a.risk_profile,
                  m.max_position_quantity,m.initial_cash,m.max_single_position_ratio,
                  m.max_total_exposure,m.max_daily_loss_ratio,m.max_trade_risk_ratio
           FROM fusion_live_approval a
           JOIN fusion_paper_method_config m
             ON m.strategy_id=a.strategy_id AND m.strategy_version=a.strategy_version
           WHERE a.approved=1 AND m.enabled=1
           ORDER BY a.strategy_id,a.strategy_version,a.regime"""
    ).fetchall()


def list_approved_enabled_strategy_versions() -> list[tuple]:
    """Read approved strategy versions used by the entry preflight."""
    ensure_schema()
    return _connect().execute(
        """SELECT a.strategy_id,a.strategy_version,a.regime,a.variant_key
           FROM fusion_live_approval a
           JOIN fusion_paper_method_config m
             ON m.strategy_id=a.strategy_id AND m.strategy_version=a.strategy_version
           WHERE a.approved=1 AND m.enabled=1"""
    ).fetchall()


def has_pending_paper_order(strategy_id: str, version: int, code: str) -> bool:
    ensure_schema()
    return _connect().execute(
        """SELECT 1 FROM fusion_paper_order
           WHERE strategy_id=? AND strategy_version=? AND code=? AND status='pending'
           LIMIT 1""",
        (strategy_id, int(version), code),
    ).fetchone() is not None


def get_open_paper_position(strategy_id: str, version: int, code: str):
    ensure_schema()
    return _connect().execute(
        """SELECT position_id,quantity,strategy_version FROM fusion_paper_position
           WHERE strategy_id=? AND strategy_version=? AND code=? AND status='open' LIMIT 1""",
        (strategy_id, int(version), code),
    ).fetchone()


def list_pending_paper_orders(limit: int = 200) -> list[tuple]:
    ensure_schema()
    return _connect().execute(
        """SELECT order_id,strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,side,position_id
           FROM fusion_paper_order WHERE status='pending' ORDER BY signal_at LIMIT ?""",
        (max(1, min(int(limit), 1000)),),
    ).fetchall()


def get_last_paper_fill_bar_at(order_id: str):
    ensure_schema()
    return _connect().execute(
        "SELECT MAX(bar_at) FROM fusion_paper_fill WHERE order_id=?", (order_id,)
    ).fetchone()[0]


def list_paper_no_fill_bar_times(order_id: str) -> list[str]:
    ensure_schema()
    return [row[0] for row in _connect().execute(
        "SELECT bar_at FROM fusion_paper_no_fill WHERE order_id=?", (order_id,)
    ).fetchall()]


def get_bond_profile_for_fill(code: str):
    return _connect().execute(
        "SELECT listing_date,status FROM bond_profile WHERE code=?", (code,)
    ).fetchone()


def list_open_paper_positions() -> list[tuple]:
    ensure_schema()
    return _connect().execute(
        """SELECT position_id,strategy_id,strategy_version,code,market_regime,
                  variant_key,entry_price,quantity,entry_at
           FROM fusion_paper_position WHERE status='open' ORDER BY entry_at"""
    ).fetchall()


def has_pending_paper_exit_order(position_id: str) -> bool:
    ensure_schema()
    return _connect().execute(
        """SELECT 1 FROM fusion_paper_order WHERE position_id=? AND side='SELL'
           AND status='pending' LIMIT 1""",
        (position_id,),
    ).fetchone() is not None



def list_closed_paper_positions_for_degradation() -> list[tuple]:
    ensure_schema()
    return _connect().execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                  entry_price,exit_quantity,realized_pnl,exit_at
           FROM fusion_paper_position
           WHERE status='closed' AND exit_quantity>0 AND entry_price>0
           ORDER BY exit_at DESC"""
    ).fetchall()


def get_degradation_approval_evidence(
    strategy_id: str, version: int, regime: str, variant_key: str,
):
    ensure_schema()
    return _connect().execute(
        """SELECT evidence_json FROM fusion_live_approval
           WHERE strategy_id=? AND strategy_version=? AND regime=? AND variant_key=?""",
        (strategy_id, int(version), regime, variant_key),
    ).fetchone()


def insert_paper_degradation_alerts(values_list: list[tuple]) -> list[bool]:
    """Persist one evaluation's alert set atomically, preserving legacy commit semantics."""
    ensure_schema()
    conn = _connect()
    inserted = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        for values in values_list:
            cur = conn.execute(
                """INSERT OR IGNORE INTO fusion_paper_degradation_alert
                   (alert_id,strategy_id,strategy_version,market_regime,variant_key,code,
                    window_start,window_end,sample_count,metric,observed_value,baseline_value,
                    confidence_lower,confidence_upper,reason,evaluated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                values,
            )
            inserted.append(bool(cur.rowcount))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return inserted


def insert_paper_degradation_alert(values: tuple) -> bool:
    return insert_paper_degradation_alerts([values])[0]


def list_paper_degradation_alert_rows(strategy_id: str | None = None, limit: int = 100) -> list[tuple]:
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    sql = """SELECT alert_id,strategy_id,strategy_version,market_regime,variant_key,
                    code,window_start,window_end,sample_count,metric,observed_value,
                    baseline_value,confidence_lower,confidence_upper,reason,evaluated_at
             FROM fusion_paper_degradation_alert"""
    args = []
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args.append(strategy_id)
    sql += " ORDER BY evaluated_at DESC LIMIT ?"
    args.append(limit)
    return _connect().execute(sql, args).fetchall()




class FusionPaperLedgerRepository:
    """Infrastructure repository API for the V1 fusion paper ledger.

    Each operation retains the existing SQLite transaction boundary and uses
    stock_analysis.store (the V1 database); the V2 strategy database is untouched.
    """

    def __init__(self, connection_factory=None) -> None:
        # Default remains late-bound so legacy tests/integrations that patch
        # stock_analysis.store.connect continue to work.
        self._connection_factory = connection_factory or (lambda: store.connect())

    def __getattribute__(self, name):
        value = object.__getattribute__(self, name)
        descriptor = type(self).__dict__.get(name)
        if not isinstance(descriptor, staticmethod):
            return value

        def invoke(*args, **kwargs):
            factory = object.__getattribute__(self, "_connection_factory")
            token = _v1_connection_factory.set(factory)
            try:
                return value(*args, **kwargs)
            finally:
                _v1_connection_factory.reset(token)

        return invoke

    SCHEMA = SCHEMA
    GATE_MIN_DAYS = GATE_MIN_DAYS
    GATE_MIN_TRADES = GATE_MIN_TRADES
    GATE_MIN_WINRATE = GATE_MIN_WINRATE
    GATE_MIN_AVG_PNL = GATE_MIN_AVG_PNL
    ensure_schema = staticmethod(ensure_schema)
    _record_paper_order_event = staticmethod(_record_paper_order_event)
    _finite = staticmethod(_finite)
    evaluate_live_candidate = staticmethod(evaluate_live_candidate)
    record_paper_event = staticmethod(record_paper_event)
    record_paper_no_fill = staticmethod(record_paper_no_fill)
    _exchange_local_day = staticmethod(_exchange_local_day)
    paper_summary = staticmethod(paper_summary)
    approval_gate_stats = staticmethod(approval_gate_stats)
    approval_gate = staticmethod(approval_gate)
    approve_live_variant = staticmethod(approve_live_variant)
    select_approved_variant = staticmethod(select_approved_variant)
    open_paper_position = staticmethod(open_paper_position)
    close_paper_position = staticmethod(close_paper_position)
    expire_pending_paper_orders = staticmethod(expire_pending_paper_orders)
    cancel_paper_order = staticmethod(cancel_paper_order)
    get_paper_order_trace = staticmethod(get_paper_order_trace)
    list_paper_order_events = staticmethod(list_paper_order_events)
    list_paper_orders = staticmethod(list_paper_orders)
    list_paper_positions = staticmethod(list_paper_positions)
    enqueue_paper_order = staticmethod(enqueue_paper_order)
    enqueue_paper_exit_order = staticmethod(enqueue_paper_exit_order)
    apply_paper_exit_fill = staticmethod(apply_paper_exit_fill)
    apply_paper_fill = staticmethod(apply_paper_fill)
    create_manual_paper_account = staticmethod(create_manual_paper_account)
    list_manual_paper_accounts = staticmethod(list_manual_paper_accounts)
    get_manual_paper_account = staticmethod(get_manual_paper_account)
    list_enabled_approvals_with_method_config = staticmethod(list_enabled_approvals_with_method_config)
    list_approved_enabled_strategy_versions = staticmethod(list_approved_enabled_strategy_versions)
    has_pending_paper_order = staticmethod(has_pending_paper_order)
    get_open_paper_position = staticmethod(get_open_paper_position)
    list_pending_paper_orders = staticmethod(list_pending_paper_orders)
    get_last_paper_fill_bar_at = staticmethod(get_last_paper_fill_bar_at)
    list_paper_no_fill_bar_times = staticmethod(list_paper_no_fill_bar_times)
    get_bond_profile_for_fill = staticmethod(get_bond_profile_for_fill)
    list_open_paper_positions = staticmethod(list_open_paper_positions)
    has_pending_paper_exit_order = staticmethod(has_pending_paper_exit_order)
    list_closed_paper_positions_for_degradation = staticmethod(list_closed_paper_positions_for_degradation)
    get_degradation_approval_evidence = staticmethod(get_degradation_approval_evidence)
    insert_paper_degradation_alert = staticmethod(insert_paper_degradation_alert)
    insert_paper_degradation_alerts = staticmethod(insert_paper_degradation_alerts)
    list_paper_degradation_alert_rows = staticmethod(list_paper_degradation_alert_rows)


__all__ = ["ensure_schema", "_record_paper_order_event", "_finite", "evaluate_live_candidate", "record_paper_event", "record_paper_no_fill", "_exchange_local_day", "paper_summary", "approval_gate_stats", "approval_gate", "approve_live_variant", "select_approved_variant", "open_paper_position", "close_paper_position", "expire_pending_paper_orders", "cancel_paper_order", "get_paper_order_trace", "list_paper_order_events", "list_paper_orders", "list_paper_positions", "enqueue_paper_order", "enqueue_paper_exit_order", "apply_paper_exit_fill", "apply_paper_fill", "create_manual_paper_account", "list_manual_paper_accounts", "get_manual_paper_account", "FusionPaperLedgerRepository", "SCHEMA", "GATE_MIN_DAYS", "GATE_MIN_TRADES", "GATE_MIN_WINRATE", "GATE_MIN_AVG_PNL", "list_enabled_approvals_with_method_config", "list_approved_enabled_strategy_versions", "has_pending_paper_order", "get_open_paper_position", "list_pending_paper_orders", "get_last_paper_fill_bar_at", "list_paper_no_fill_bar_times", "get_bond_profile_for_fill", "list_open_paper_positions", "has_pending_paper_exit_order", "list_closed_paper_positions_for_degradation", "get_degradation_approval_evidence", "insert_paper_degradation_alert", "insert_paper_degradation_alerts", "list_paper_degradation_alert_rows"]
