# -*- coding: utf-8 -*-
"""策略集实时模拟引擎：选债时点、决策延迟、1分钟撮合、落库、重启恢复不重复记账、尾盘强平。"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from rs_helpers import expand_to_1m, make_bars, normalize_volume
from stock_analysis import store, strategy_set_presets as presets
from stock_analysis import strategy_set_live as live, strategy_set_rules as rs
from stock_analysis import strategy_set_store as rs_store

LIVE = datetime(2026, 10, 22)          # 合成行情的最后一个交易日（周四）
CODES = ["110001", "110002", "110003"]
ITEMS = [{"code": c, "name": f"测试转债{c}", "status": "active",
          "stock_code": f"00000{n + 1}", "listing_date": "2020-01-01"}
         for n, c in enumerate(CODES)]


def at(hhmmss: str) -> datetime:
    hour, minute, second = (int(x) for x in hhmmss.split(":"))
    return LIVE.replace(hour=hour, minute=minute, second=second)


class FakeMarket:
    """只暴露"此刻已走完"的Bar；行情可见时间由测试推进。"""

    def __init__(self, now: datetime | None = None):
        self.now = now
        self.requests = 0
        self.index = normalize_volume(make_bars(14, 221, start_price=2600.0, amp=0.006))
        self.bonds = {c: normalize_volume(make_bars(14, 31 + n, start_price=130.0))
                      for n, c in enumerate(CODES)}
        self.one_m = {c: expand_to_1m(b) for c, b in self.bonds.items()}
        self.stocks = {f"00000{n + 1}": normalize_volume(make_bars(14, 131 + n, start_price=8.0, amp=0.02))
                       for n in range(len(CODES))}

    def _visible(self, frame: pd.DataFrame) -> pd.DataFrame:
        self.requests += 1
        if self.now is None:
            return frame
        stamps = pd.to_datetime(frame["datetime"])
        return frame[stamps <= pd.Timestamp(self.now).floor("min")].reset_index(drop=True)

    def index_5m(self):
        return self._visible(self.index)

    def bond_5m(self, code):
        return self._visible(self.bonds[code])

    def stock_5m(self, stock_code):
        return self._visible(self.stocks[stock_code])

    def bond_1m(self, code):
        return self._visible(self.one_m[code])

    def candidates(self, limit=40, min_days=3):
        return list(ITEMS)[:limit]

    def profile(self, code):
        return next(item for item in ITEMS if item["code"] == code)


@pytest.fixture
def wired(monkeypatch):
    """日历按工作日；只启用一个"持有上限很大"的测试版本；只在 10:00 出现试探买点。"""
    monkeypatch.setattr(store, "_calendar_loaded", True)
    monkeypatch.setattr(store, "_calendar_holidays", set())
    presets.ensure_presets()
    for config in rs_store.list_run_configs():
        rs_store.set_run_config(config["strategy_id"], config["version"], paper_enabled=False)
    base = presets.preset("rs_node_kdj")
    tuned = base.with_rules(base.rules.with_overrides(max_hold_bars=100))
    version = rs_store.save_version(tuned, actor="test", reason="实时引擎测试", parent_version=1)["version"]
    rs_store.set_run_config("rs_node_kdj", version, paper_enabled=True, is_active=True)
    real = rs.rule_signals

    def forced(frame, p):
        sig = {k: v.copy() for k, v in real(frame, p).items()}
        n = len(frame)
        for key in ("t1", "t2", "t3", "sell_rule", "gate_green", "habit_late_exit", "habit_morning_exit"):
            sig[key] = np.zeros(n, dtype=bool)
        sig["gate_ok"] = np.ones(n, dtype=bool)
        sig["t1"] = (frame["dt"] == pd.Timestamp("2026-10-22 10:00")).to_numpy()
        return sig

    monkeypatch.setattr(rs, "rule_signals", forced)
    return "rs_node_kdj", version


def _events(sid, version, event_type):
    return rs_store.list_events(source="paper", strategy_id=sid, version=version, event_type=event_type)


def test_live_engine_selects_pool_decides_on_nodes_and_fills_on_next_minute(wired):
    sid, version = wired
    market = FakeMarket(at("09:45:30"))
    engine = live.RuleSetLiveEngine(market=market, decision_delay_seconds=20)
    result = engine.tick(at("09:45:30"))
    key = (sid, version)
    assert result["slots"] == 1 and "skipped" not in result
    session = engine.sessions[key]
    assert sorted(session.pool) == sorted(CODES)                 # 09:45 选债定池
    pool = _events(sid, version, "pool")
    assert len(pool) == 1 and pool[0]["detail"]["picked"] and pool[0]["occurred_at"].endswith("09:45:00")
    requests_after_selection = market.requests
    for hhmmss in ("09:50:10", "09:50:25", "09:55:25"):
        market.now = at(hhmmss)
        # 09:50:10 还不做 09:50 的决策：边界后要等行情落库
        assert engine.tick(at(hhmmss))["slots"] == (0 if hhmmss == "09:50:10" else 1)
    assert market.requests > requests_after_selection
    assert not session.pending and not session.fills
    # 10:00 决策点：三只券都出现试探买点 → 买入委托 + 原因落库
    market.now = at("10:00:30")
    assert engine.tick(at("10:00:30"))["slots"] == 1
    assert sorted(session.pending) == sorted(CODES)
    signals = [e for e in _events(sid, version, "signal") if e["side"] == "BUY"]
    assert len(signals) == 3
    assert all(e["occurred_at"].endswith("10:00:00") and "试探建仓至目标仓位20%" in e["reason"]
               and e["stage"] == "t1" for e in signals)
    assert all(e["detail"]["met"] and e["detail"]["values"]["phase"] == "AT" for e in signals)
    assert len(rs_store.list_orders(sid, version, status="pending")) == 3
    board = next(b for b in engine.board_rows() if (b["strategy_id"], b["version"]) == key)
    assert board["slot"].endswith("10:00:00")
    assert all(r["verdict"] == "买入委托待成交" and r["checklist"] for r in board["rows"])
    # 10:01：信号后第一分钟Bar走完即成交
    market.now = at("10:01:10")
    assert engine.tick(at("10:01:10"))["fills"] == 3
    fills = rs_store.list_fills(source="paper", strategy_id=sid, version=version)
    assert len(fills) == 3 and all(f["bar_end"].endswith("10:01:00") and f["side"] == "BUY" for f in fills)
    opened = rs_store.list_positions(sid, version, status="open")
    assert sorted(p["code"] for p in opened) == sorted(CODES)
    assert rs_store.get_account(sid, version, "paper")["cash"] < 1_000_000
    assert engine.market_gate()["as_of"].endswith("10:00:00")
    status = engine.status()
    assert status["sessions"][0]["positions"] == 3 and status["paper_only"] is True
    assert engine.tick(at("12:00:00"))["skipped"] == "not_trading_time"     # 午休


def test_restart_restores_ledger_without_double_booking_and_exits_before_close(wired):
    sid, version = wired
    market = FakeMarket()
    engine = live.RuleSetLiveEngine(market=market, decision_delay_seconds=20)
    for hhmmss in ("09:45:30", "10:00:30", "10:01:10"):
        market.now = at(hhmmss)
        engine.tick(at(hhmmss))
    before = rs_store.list_fills(source="paper", strategy_id=sid, version=version)
    session = engine.sessions[(sid, version)]
    assert len(before) == 3
    # ---- 模拟重启：新引擎实例从账本恢复；同一时点不重复决策、不重复入账 ----
    market2 = FakeMarket(at("10:02:10"))
    engine2 = live.RuleSetLiveEngine(market=market2, decision_delay_seconds=20)
    result = engine2.tick(at("10:02:10"))
    key = (sid, version)
    restored = engine2.sessions[key]
    assert result["slots"] == 0 and result["fills"] == 0
    assert sorted(restored.positions) == sorted(CODES) and not restored.pending
    assert restored.cash == pytest.approx(session.cash)
    assert len(rs_store.list_fills(source="paper", strategy_id=sid, version=version)) == 3
    assert restored.rounds_today[CODES[0]] == 1
    # ---- 尾盘：14:55 强平信号 → 14:56 成交 → 回合入账 ----
    engine2.last_slot[key] = pd.Timestamp("2026-10-22 14:50")
    market2.now = at("14:55:30")
    engine2.tick(at("14:55:30"))
    sells = [e for e in _events(sid, version, "signal") if e["side"] == "SELL"]
    assert len(sells) == 3 and all("尾盘强平" in e["reason"] for e in sells)
    market2.now = at("14:56:10")
    assert engine2.tick(at("14:56:10"))["fills"] == 3
    trades = rs_store.list_trades(source="paper", strategy_id=sid, version=version)
    assert len(trades) == 3
    assert all(t["entry_at"].endswith("10:01:00") and t["exit_at"].endswith("14:56:00") for t in trades)
    assert all("尾盘强平" in t["exit_reason"] and "试探建仓" in t["entry_reason"] for t in trades)
    assert rs_store.list_positions(sid, version, status="open") == []
    assert rs_store.list_orders(sid, version, status="pending") == []
    assert rs_store.trade_metrics("paper", sid, version)["trades"] == 3
    assert rs_store.active_versions()[sid] == version


def test_pending_order_survives_restart_and_fills_once(wired):
    """在途委托跨重启：已入账的成交不重复，剩余部分继续撮合。"""
    sid, version = wired
    market = FakeMarket()
    engine = live.RuleSetLiveEngine(market=market, decision_delay_seconds=20)
    for hhmmss in ("09:45:30", "10:00:30"):
        market.now = at(hhmmss)
        engine.tick(at(hhmmss))
    market2 = FakeMarket(at("10:03:10"))
    engine2 = live.RuleSetLiveEngine(market=market2, decision_delay_seconds=20)
    engine2.tick(at("10:03:10"))
    fills = rs_store.list_fills(source="paper", strategy_id=sid, version=version)
    assert len(fills) == 3 and all(f["bar_end"].endswith("10:01:00") for f in fills)
    assert engine2.sessions[(sid, version)].pending == {}
    assert len(_events(sid, version, "signal")) == 3                # 重启不会重发买入信号


def test_engine_thread_lifecycle(monkeypatch):
    monkeypatch.setattr(store, "is_trading_time", lambda now=None: False)
    engine = live.RuleSetLiveEngine(market=FakeMarket(), interval_seconds=5)
    assert engine.start() is True
    assert engine.start() is False                                   # 单实例
    assert engine.stop(timeout=5) is True
    assert engine.status()["running"] is False
    assert engine.start() is True and engine.stop(timeout=5) is True
    assert engine.market_gate()["regime15"] == "unknown"            # 尚无决策点时明确未知
