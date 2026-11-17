# -*- coding: utf-8 -*-
"""融合策略实时决策与模拟交易账本。

本模块不连接真实券商、不发真实委托。实时评估只接受带时间戳的行情快照，
并执行数据新鲜度、市场状态、策略版本、流动性和账户风险闸门。
"""
from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from . import store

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
  exit_at TEXT, exit_price REAL, exit_fee REAL, realized_pnl REAL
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
"""


def ensure_schema() -> None:
    conn = store.connect()
    conn.executescript(SCHEMA)
    # 兼容已存在的模拟委托表：增量增加成交汇总持仓关联，不丢弃历史委托。
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_paper_order)")}
    if "position_id" not in columns:
        conn.execute("ALTER TABLE fusion_paper_order ADD COLUMN position_id TEXT")
        conn.commit()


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
    if event_type not in ("signal", "entry", "exit", "risk_reject"):
        raise ValueError("event_type仅支持signal/entry/exit/risk_reject")
    event_id = str(event.get("event_id") or uuid.uuid4())
    values = (
        event_id, event_type, str(event["code"]), str(event["strategy_id"]),
        int(event["strategy_version"]), str(event["occurred_at"]),
        str(event["market_regime"]), event.get("signal_score"), event.get("price"),
        event.get("quantity"), event.get("amount"), event.get("pnl"),
        str(event.get("reason", "")), json.dumps(event, ensure_ascii=False, default=str),
    )
    conn = store.connect()
    conn.execute("""INSERT INTO fusion_paper_event
      (event_id,event_type,code,strategy_id,strategy_version,occurred_at,market_regime,
       signal_score,price,quantity,amount,pnl,reason,payload_json)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
    conn.commit()
    return {"event_id": event_id, "event_type": event_type, "persisted": True}


def paper_summary(strategy_id: str | None = None) -> dict:
    ensure_schema()
    conn = store.connect()
    where, args = (" WHERE strategy_id=?", [strategy_id]) if strategy_id else ("", [])
    rows = conn.execute(
        "SELECT event_type, COUNT(*), COALESCE(SUM(pnl),0) FROM fusion_paper_event"
        + where + " GROUP BY event_type", args).fetchall()
    events = conn.execute(
        "SELECT event_type,code,occurred_at,market_regime,signal_score,price,quantity,amount,pnl,reason "
        "FROM fusion_paper_event" + where + " ORDER BY occurred_at DESC LIMIT 500", args).fetchall()
    return {"counts": {r[0]: r[1] for r in rows}, "pnl_by_event": {r[0]: round(r[2], 4) for r in rows},
            "events": [dict(zip(("event_type","code","occurred_at","market_regime","signal_score",
                                "price","quantity","amount","pnl","reason"), row)) for row in events]}


def approve_live_variant(strategy_id: str, version: int, regime: str, variant_key: str,
                         risk_profile: str, evidence: dict, approved: bool) -> dict:
    """保存人工批准状态；不因回测收益自动批准。"""
    ensure_schema()
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        raise ValueError("不支持的市场状态")
    if not strategy_id or version < 1 or not variant_key or not risk_profile:
        raise ValueError("策略版本、规律组合和风险画像不能为空")
    now = datetime.now(timezone.utc).isoformat()
    store.connect().execute("""INSERT INTO fusion_live_approval
      (strategy_id,strategy_version,regime,variant_key,risk_profile,evidence_json,approved,updated_at)
      VALUES (?,?,?,?,?,?,?,?)
      ON CONFLICT(strategy_id,strategy_version,regime) DO UPDATE SET
      variant_key=excluded.variant_key,risk_profile=excluded.risk_profile,
      evidence_json=excluded.evidence_json,approved=excluded.approved,updated_at=excluded.updated_at""",
      (strategy_id, version, regime, variant_key, risk_profile,
       json.dumps(evidence, ensure_ascii=False, default=str), int(bool(approved)), now))
    store.connect().commit()
    return {"strategy_id": strategy_id, "version": version, "regime": regime,
            "variant_key": variant_key, "risk_profile": risk_profile,
            "approved": bool(approved), "updated_at": now}



def select_approved_variant(strategy_id: str, version: int, regime: str) -> dict | None:
    """按策略版本和当前市场状态选择唯一已批准组合；无批准记录则返回None。"""
    ensure_schema()
    row = store.connect().execute(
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
    """按模拟成交价开仓；持仓以唯一position_id管理，不重复开同券同策略仓位。"""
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
    conn = store.connect()
    exists = conn.execute(
        "SELECT position_id FROM fusion_paper_position WHERE strategy_id=? AND code=? AND status='open'",
        (strategy_id, code),
    ).fetchone()
    if exists:
        raise ValueError("该策略下该转债已有未平仓模拟持仓")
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
    conn = store.connect()
    row = conn.execute(
        "SELECT strategy_id,strategy_version,code,market_regime,entry_price,quantity,entry_fee "
        "FROM fusion_paper_position WHERE position_id=? AND status='open'",
        (position_id,),
    ).fetchone()
    if not row:
        raise ValueError("模拟持仓不存在或已经平仓")
    strategy_id, version, code, regime, entry_price, quantity, entry_fee = row
    pnl = (price - float(entry_price)) * int(quantity) - float(entry_fee) - fee
    changed = conn.execute("""UPDATE fusion_paper_position
      SET status='closed',exit_at=?,exit_price=?,exit_fee=?,realized_pnl=?
      WHERE position_id=? AND status='open'""",
      (occurred_at, price, fee, pnl, position_id)).rowcount
    if changed != 1:
        raise ValueError("模拟持仓状态已变化，请刷新后重试")
    conn.commit()
    record_paper_event({
        "event_type": "exit", "code": code, "strategy_id": strategy_id,
        "strategy_version": version, "occurred_at": occurred_at,
        "market_regime": regime, "price": price, "quantity": quantity,
        "amount": price * quantity, "pnl": pnl, "reason": reason,
        "position_id": position_id, "fee": fee,
    })
    return {"position_id": position_id, "status": "closed",
            "realized_pnl": round(pnl, 2), "entry_price": entry_price,
            "exit_price": price, "quantity": quantity}


def list_paper_positions(strategy_id: str | None = None) -> dict:
    ensure_schema()
    sql = ("SELECT position_id,strategy_id,strategy_version,code,market_regime,variant_key,"
           "entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,exit_fee,realized_pnl "
           "FROM fusion_paper_position")
    args = ()
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args = (strategy_id,)
    sql += " ORDER BY entry_at DESC LIMIT 500"
    rows = store.connect().execute(sql, args).fetchall()
    fields = ("position_id","strategy_id","strategy_version","code","market_regime","variant_key",
              "entry_at","entry_price","quantity","entry_fee","status","exit_at","exit_price",
              "exit_fee","realized_pnl")
    return {"positions": [dict(zip(fields, row)) for row in rows]}


def enqueue_paper_order(strategy_id: str, version: int, code: str, regime: str,
                        variant_key: str, signal_at: str, expires_at: str,
                        quantity: int) -> dict:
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
    if expiry_ts <= signal_ts:
        raise ValueError("委托失效时间必须晚于信号时间")
    approval = select_approved_variant(strategy_id, version, regime)
    if not approval or approval["variant_key"] != variant_key:
        raise ValueError("该市场状态下的规律组合未获批准，禁止创建模拟委托")
    now = datetime.now(timezone.utc).isoformat()
    order_id = uuid.uuid4().hex
    store.connect().execute(
        """INSERT INTO fusion_paper_order
        (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
         signal_at,expires_at,requested_quantity,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (order_id,strategy_id,int(version),code,regime,variant_key,
         signal_ts.isoformat(),expiry_ts.isoformat(),quantity,now,now))
    store.connect().commit()
    return {"order_id": order_id, "status": "pending",
            "requested_quantity": quantity, "filled_quantity": 0}


def apply_paper_fill(order_id: str, bar_at: str, price: float, quantity: int,
                     fee: float = 0.0, slippage: float = 0.0) -> dict:
    """登记部分/全部买入成交，并在同一事务内累计到模拟持仓。

    quantity 由撮合适配器按行情成交量单位、参与率和剩余委托量计算；
    本函数负责因果校验、成交幂等、委托状态和持仓均价/费用汇总。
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
    try:
        bar_ts = datetime.fromisoformat(str(bar_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("成交bar时间必须是ISO-8601时间戳") from exc
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.replace(tzinfo=timezone.utc)
    conn = store.connect()
    row = conn.execute(
        """SELECT strategy_id,strategy_version,code,market_regime,variant_key,
                  signal_at,expires_at,requested_quantity,filled_quantity,status,position_id
           FROM fusion_paper_order WHERE order_id=?""", (order_id,)).fetchone()
    if not row:
        raise ValueError("模拟委托不存在")
    (strategy_id, version, code, regime, variant_key, signal_at, expires_at,
     requested, filled_before, status_before, position_id) = row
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
        raise ValueError("策略批准已撤销或发生变化，禁止继续成交")
    effective_price = price * (1 + slippage)
    fill_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    new_position_id = position_id or uuid.uuid4().hex
    try:
        conn.execute("BEGIN IMMEDIATE")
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
 -*- coding: utf-8 -*-
"""融合策略实时决策与模拟交易账本。

本模块不连接真实券商、不发真实委托。实时评估只接受带时间戳的行情快照，
并执行数据新鲜度、市场状态、策略版本、流动性和账户风险闸门。
"""
from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from . import store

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
  exit_at TEXT, exit_price REAL, exit_fee REAL, realized_pnl REAL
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
"""


def ensure_schema() -> None:
    conn = store.connect()
    conn.executescript(SCHEMA)
    # 兼容已存在的模拟委托表：增量增加成交汇总持仓关联，不丢弃历史委托。
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fusion_paper_order)")}
    if "position_id" not in columns:
        conn.execute("ALTER TABLE fusion_paper_order ADD COLUMN position_id TEXT")
        conn.commit()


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
    if event_type not in ("signal", "entry", "exit", "risk_reject"):
        raise ValueError("event_type仅支持signal/entry/exit/risk_reject")
    event_id = str(event.get("event_id") or uuid.uuid4())
    values = (
        event_id, event_type, str(event["code"]), str(event["strategy_id"]),
        int(event["strategy_version"]), str(event["occurred_at"]),
        str(event["market_regime"]), event.get("signal_score"), event.get("price"),
        event.get("quantity"), event.get("amount"), event.get("pnl"),
        str(event.get("reason", "")), json.dumps(event, ensure_ascii=False, default=str),
    )
    conn = store.connect()
    conn.execute("""INSERT INTO fusion_paper_event
      (event_id,event_type,code,strategy_id,strategy_version,occurred_at,market_regime,
       signal_score,price,quantity,amount,pnl,reason,payload_json)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
    conn.commit()
    return {"event_id": event_id, "event_type": event_type, "persisted": True}


def paper_summary(strategy_id: str | None = None) -> dict:
    ensure_schema()
    conn = store.connect()
    where, args = (" WHERE strategy_id=?", [strategy_id]) if strategy_id else ("", [])
    rows = conn.execute(
        "SELECT event_type, COUNT(*), COALESCE(SUM(pnl),0) FROM fusion_paper_event"
        + where + " GROUP BY event_type", args).fetchall()
    events = conn.execute(
        "SELECT event_type,code,occurred_at,market_regime,signal_score,price,quantity,amount,pnl,reason "
        "FROM fusion_paper_event" + where + " ORDER BY occurred_at DESC LIMIT 500", args).fetchall()
    return {"counts": {r[0]: r[1] for r in rows}, "pnl_by_event": {r[0]: round(r[2], 4) for r in rows},
            "events": [dict(zip(("event_type","code","occurred_at","market_regime","signal_score",
                                "price","quantity","amount","pnl","reason"), row)) for row in events]}


def approve_live_variant(strategy_id: str, version: int, regime: str, variant_key: str,
                         risk_profile: str, evidence: dict, approved: bool) -> dict:
    """保存人工批准状态；不因回测收益自动批准。"""
    ensure_schema()
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        raise ValueError("不支持的市场状态")
    if not strategy_id or version < 1 or not variant_key or not risk_profile:
        raise ValueError("策略版本、规律组合和风险画像不能为空")
    now = datetime.now(timezone.utc).isoformat()
    store.connect().execute("""INSERT INTO fusion_live_approval
      (strategy_id,strategy_version,regime,variant_key,risk_profile,evidence_json,approved,updated_at)
      VALUES (?,?,?,?,?,?,?,?)
      ON CONFLICT(strategy_id,strategy_version,regime) DO UPDATE SET
      variant_key=excluded.variant_key,risk_profile=excluded.risk_profile,
      evidence_json=excluded.evidence_json,approved=excluded.approved,updated_at=excluded.updated_at""",
      (strategy_id, version, regime, variant_key, risk_profile,
       json.dumps(evidence, ensure_ascii=False, default=str), int(bool(approved)), now))
    store.connect().commit()
    return {"strategy_id": strategy_id, "version": version, "regime": regime,
            "variant_key": variant_key, "risk_profile": risk_profile,
            "approved": bool(approved), "updated_at": now}



def select_approved_variant(strategy_id: str, version: int, regime: str) -> dict | None:
    """按策略版本和当前市场状态选择唯一已批准组合；无批准记录则返回None。"""
    ensure_schema()
    row = store.connect().execute(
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
    """按模拟成交价开仓；持仓以唯一position_id管理，不重复开同券同策略仓位。"""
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
    conn = store.connect()
    exists = conn.execute(
        "SELECT position_id FROM fusion_paper_position WHERE strategy_id=? AND code=? AND status='open'",
        (strategy_id, code),
    ).fetchone()
    if exists:
        raise ValueError("该策略下该转债已有未平仓模拟持仓")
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
    conn = store.connect()
    row = conn.execute(
        "SELECT strategy_id,strategy_version,code,market_regime,entry_price,quantity,entry_fee "
        "FROM fusion_paper_position WHERE position_id=? AND status='open'",
        (position_id,),
    ).fetchone()
    if not row:
        raise ValueError("模拟持仓不存在或已经平仓")
    strategy_id, version, code, regime, entry_price, quantity, entry_fee = row
    pnl = (price - float(entry_price)) * int(quantity) - float(entry_fee) - fee
    changed = conn.execute("""UPDATE fusion_paper_position
      SET status='closed',exit_at=?,exit_price=?,exit_fee=?,realized_pnl=?
      WHERE position_id=? AND status='open'""",
      (occurred_at, price, fee, pnl, position_id)).rowcount
    if changed != 1:
        raise ValueError("模拟持仓状态已变化，请刷新后重试")
    conn.commit()
    record_paper_event({
        "event_type": "exit", "code": code, "strategy_id": strategy_id,
        "strategy_version": version, "occurred_at": occurred_at,
        "market_regime": regime, "price": price, "quantity": quantity,
        "amount": price * quantity, "pnl": pnl, "reason": reason,
        "position_id": position_id, "fee": fee,
    })
    return {"position_id": position_id, "status": "closed",
            "realized_pnl": round(pnl, 2), "entry_price": entry_price,
            "exit_price": price, "quantity": quantity}


def list_paper_positions(strategy_id: str | None = None) -> dict:
    ensure_schema()
    sql = ("SELECT position_id,strategy_id,strategy_version,code,market_regime,variant_key,"
           "entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,exit_fee,realized_pnl "
           "FROM fusion_paper_position")
    args = ()
    if strategy_id:
        sql += " WHERE strategy_id=?"
        args = (strategy_id,)
    sql += " ORDER BY entry_at DESC LIMIT 500"
    rows = store.connect().execute(sql, args).fetchall()
    fields = ("position_id","strategy_id","strategy_version","code","market_regime","variant_key",
              "entry_at","entry_price","quantity","entry_fee","status","exit_at","exit_price",
              "exit_fee","realized_pnl")
    return {"positions": [dict(zip(fields, row)) for row in rows]}


def enqueue_paper_order(strategy_id: str, version: int, code: str, regime: str,
                        variant_key: str, signal_at: str, expires_at: str,
                        quantity: int) -> dict:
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
    if expiry_ts <= signal_ts:
        raise ValueError("委托失效时间必须晚于信号时间")
    approval = select_approved_variant(strategy_id, version, regime)
    if not approval or approval["variant_key"] != variant_key:
        raise ValueError("该市场状态下的规律组合未获批准，禁止创建模拟委托")
    now = datetime.now(timezone.utc).isoformat()
    order_id = uuid.uuid4().hex
    store.connect().execute(
        """INSERT INTO fusion_paper_order
        (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
         signal_at,expires_at,requested_quantity,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (order_id,strategy_id,int(version),code,regime,variant_key,
         signal_ts.isoformat(),expiry_ts.isoformat(),quantity,now,now))
    store.connect().commit()
    return {"order_id": order_id, "status": "pending",
            "requested_quantity": quantity, "filled_quantity": 0}


def apply_paper_fill(order_id: str, bar_at: str, price: float, quantity: int,
                     fee: float = 0.0, slippage: float = 0.0) -> dict:
    """登记由行情适配器确认的模拟成交量；拒绝信号bar成交、超量和重复bar成交。

    quantity 必须由撮合适配器按实际成交量单位/参与率换算后传入，本函数不猜测行情volume单位。
    """
    ensure_schema()
    price = _finite(price, "模拟成交价格", 0.01)
    fee = _finite(fee, "成交费用")
    slippage = _finite(slippage, "滑点", 0.0)
    quantity = int(quantity)
    if quantity < 10 or quantity % 10:
        raise ValueError("成交数量必须是10张的整数倍")
    try:
        bar_ts = datetime.fromisoformat(str(bar_at).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("成交bar时间必须是ISO-8601时间戳") from exc
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.replace(tzinfo=timezone.utc)
    conn = store.connect()
    row = conn.execute(
        """SELECT signal_at,expires_at,requested_quantity,filled_quantity,status
           FROM fusion_paper_order WHERE order_id=?""", (order_id,)).fetchone()
    if not row:
        raise ValueError("模拟委托不存在")
    signal_ts = datetime.fromisoformat(row[0])
    expiry_ts = datetime.fromisoformat(row[1])
    if signal_ts.tzinfo is None:
        signal_ts = signal_ts.replace(tzinfo=timezone.utc)
    if expiry_ts.tzinfo is None:
        expiry_ts = expiry_ts.replace(tzinfo=timezone.utc)
    if bar_ts <= signal_ts:
        raise ValueError("成交bar必须严格晚于信号bar，禁止同bar前视成交")
    if bar_ts > expiry_ts:
        raise ValueError("委托已超过有效期")
    if row[4] != "pending":
        raise ValueError("委托已完成或已取消")
    remaining = int(row[2]) - int(row[3])
    if quantity > remaining:
        raise ValueError("成交数量超过委托剩余数量")
    fill_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO fusion_paper_fill
        (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
        VALUES (?,?,?,?,?,?,?,?)""",
        (fill_id,order_id,bar_ts.isoformat(),price,quantity,fee,slippage,now))
    filled = int(row[3]) + quantity
    status = "filled" if filled == int(row[2]) else "pending"
    conn.execute(
        "UPDATE fusion_paper_order SET filled_quantity=?,status=?,updated_at=? WHERE order_id=?",
        (filled,status,now,order_id))
    conn.commit()
    return {"fill_id": fill_id, "order_id": order_id, "status": status,
            "fill_quantity": quantity, "filled_quantity": filled,
            "remaining_quantity": int(row[2]) - filled,
            "effective_price": round(price * (1 + slippage), 6),
            "fee": fee}
