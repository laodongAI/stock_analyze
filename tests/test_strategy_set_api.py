# -*- coding: utf-8 -*-
"""策略集监控 API 契约：只读端点、参数校验、引擎开关、版本运行配置。"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from rs_helpers import make_code_data
from server.app import app
from stock_analysis import store
from stock_analysis import strategy_set_backtest, strategy_set_live
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_store as rs_store

client = TestClient(app)   # 不用 with：避免触发 startup 钩子拉起后台线程


def test_read_endpoints_return_ok_contracts():
    presets.ensure_presets()
    overview = client.get("/api/strategy/sets/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["ok"] is True and body["paper_only"] is True
    assert {"node_clock", "market_gate", "engine", "sets", "as_of"} <= set(body)
    assert len(body["sets"]) >= 6
    node_set = next(s for s in body["sets"] if s["strategy_id"] == "rs_node_kdj")
    assert {"latest_version", "active_version", "paper", "backtest", "live", "versions"} <= set(node_set)
    assert node_set["paper"]["today"]["trades"] >= 0 and "name" in node_set
    clock = body["node_clock"]
    assert {"phase", "in_window", "next_node", "seconds_to_next_node", "market_open"} <= set(clock)
    assert body["engine"]["paper_only"] is True and "running" in body["engine"]
    assert body["market_gate"]["index_code"] == "399006"
    assert client.get("/api/strategy/sets/board").json()["ok"] is True
    positions = client.get("/api/strategy/sets/positions").json()
    assert positions["ok"] is True and isinstance(positions["positions"], list)
    for path in ("trades?source=paper", "fills?source=replay", "events?source=paper&event_type=blocked"):
        response = client.get(f"/api/strategy/sets/{path}")
        assert response.status_code == 200 and response.json()["ok"] is True
    assert client.get("/api/strategy/sets/trades?source=bogus").status_code == 400
    assert client.get("/api/strategy/sets/fills?source=bogus").status_code == 400
    status = client.get("/api/strategy/sets/backtest/status").json()
    assert status["ok"] is True and "running" in status and "phase" in status
    assert client.get("/api/strategy/sets/backtest/result").status_code in (200, 404)
    compare = client.get("/api/strategy/sets/compare").json()
    assert compare["ok"] is True and {"strategy_id", "version", "backtest", "paper", "is_active"} <= set(
        compare["rows"][0])
    versions = client.get("/api/strategy/sets/versions").json()
    assert versions["ok"] is True and len(versions["versions"]) >= 6


def test_node_clock_phases(monkeypatch):
    from stock_analysis import strategy_set_views as views
    monkeypatch.setattr(store, "_calendar_loaded", True)
    monkeypatch.setattr(store, "_calendar_holidays", set())
    pre = views.node_clock(store._exchange_local_datetime(datetime(2026, 10, 22, 9, 58)))
    assert pre["phase"] == "PRE" and pre["in_window"] and pre["next_node"] == "10:00" and pre["minutes_to_node"] == 2
    at = views.node_clock(store._exchange_local_datetime(datetime(2026, 10, 22, 10, 0)))
    assert at["phase"] == "AT" and at["minutes_to_node"] == 0
    off = views.node_clock(store._exchange_local_datetime(datetime(2026, 10, 22, 10, 8)))
    assert off["in_window"] is False and off["next_node"] == "10:15" and off["seconds_to_next_node"] == 7 * 60
    lunch = views.node_clock(store._exchange_local_datetime(datetime(2026, 10, 22, 12, 0)))
    assert lunch["market_open"] is False and lunch["phase"] == "closed" and lunch["next_node"] == "13:15"


def test_engine_start_stop_and_version_controls(monkeypatch):
    monkeypatch.setattr(store, "is_trading_time", lambda now=None: False)   # 线程只空转，不触网
    started = client.post("/api/strategy/sets/engine/start")
    assert started.status_code == 200 and started.json()["started"] is True
    assert strategy_set_live.live_engine.status()["running"] is True
    stopped = client.post("/api/strategy/sets/engine/stop")
    assert stopped.status_code == 200 and stopped.json()["stopped"] is True
    assert strategy_set_live.live_engine.status()["running"] is False

    base = replace(presets.preset("rs_ma_breakout"), strategy_id="rs_t_api", name="接口测试集")
    rs_store.save_version(base, actor="test", reason="v1")
    rs_store.save_version(base.with_rules(base.rules.with_overrides(vol_ratio_min=1.55)), actor="test", reason="v2")
    first = client.post("/api/strategy/sets/versions/rs_t_api/1/activate")
    assert first.status_code == 200 and first.json()["config"]["is_active"] is True
    client.post("/api/strategy/sets/versions/rs_t_api/2/activate")
    configs = {c["version"]: c for c in rs_store.list_run_configs() if c["strategy_id"] == "rs_t_api"}
    assert configs[2]["is_active"] is True and configs[1]["is_active"] is False
    paper = client.post("/api/strategy/sets/versions/rs_t_api/2/paper", json={"enabled": True})
    assert paper.status_code == 200 and paper.json()["config"]["paper_enabled"] is True
    client.post("/api/strategy/sets/versions/rs_t_api/2/paper", json={"enabled": False})
    assert rs_store.get_run_config("rs_t_api", 2)["paper_enabled"] is False
    assert client.post("/api/strategy/sets/versions/rs_t_api/99/activate").status_code == 400
    assert client.post("/api/strategy/sets/backtest/run", json={"strategy_ids": "rs_node_kdj"}).status_code == 400
    assert client.post("/api/strategy/sets/backtest/run",
                       json={"strategy_ids": ["rs_nope"]}).status_code == 400
    accepted = client.post("/api/strategy/sets/backtest/run", json={"window_days": 5, "max_codes": 3})
    assert accepted.status_code == 200 and accepted.json()["ok"] is True
    final = strategy_set_backtest.wait(timeout=120)
    assert final["running"] is False


def test_backtest_run_rejects_when_busy(monkeypatch):
    monkeypatch.setitem(strategy_set_backtest._state, "running", True)
    try:
        response = client.post("/api/strategy/sets/backtest/run", json={})
        assert response.status_code == 400 and "在运行" in response.json()["error"]
    finally:
        monkeypatch.setitem(strategy_set_backtest._state, "running", False)


def test_review_iterations_and_kline_endpoints():
    from rs_helpers import START, make_bars
    from stock_analysis import strategy_set_evolution as evolution

    presets.ensure_presets()
    review = client.get("/api/strategy/sets/review").json()
    assert review["ok"] and review["paper_only"] is True and isinstance(review["available"], list)
    iterations = client.get("/api/strategy/sets/iterations").json()
    assert iterations["ok"] and isinstance(iterations["iterations"], list)
    assert iterations["status"]["guards"]["cost_scale"] == 2.0 and iterations["status"]["promotion"]["min_days"] == 3
    assert client.get("/api/strategy/sets/iterations").json()["status"]["thread_alive"] is False
    assert client.get("/api/strategy/sets/iterations/nope").status_code == 404
    assert client.post("/api/strategy/sets/review/run", json={"strategy_ids": "rs_node_kdj"}).status_code == 400
    assert client.post("/api/strategy/sets/iterations/run", json={"strategy_ids": ["rs_nope"]}).status_code == 400
    missing = client.get("/api/strategy/sets/kline?code=110001&day=2026-10-05")
    assert missing.status_code == 400 and "5分钟数据" in missing.json()["error"]
    assert client.get("/api/strategy/sets/kline?code=110001&day=2026-10-05&source=bogus").status_code == 400

    # 复盘K线：本地沉淀 → 当日48根5分钟Bar + 指标；复盘标点与监控池状态按策略集/版本叠加
    days = 6
    bond = make_bars(days, seed=21)
    stock = make_bars(days, seed=121, start_price=8.0, amp=0.02)
    index = make_bars(days, seed=221, start_price=2600.0, amp=0.006)
    store.merge_minute("bond", "110078", "5", bond)
    store.merge_minute("stock", "000078", "5", stock)
    store.merge_minute("index", "399006", "5", index)
    store.upsert_bond_profiles([{"code": "110078", "name": "复盘测试转债", "status": "active",
                                 "listing_date": "2020-01-01", "delist_date": None, "expire_date": None,
                                 "rating": None, "issue_scale": None, "coupon_ir": None, "convert_price": None,
                                 "stock_code": "000078", "stock_name": "正股78"}])
    day = str(pd.bdate_range(START, periods=days)[-1].date())
    kline = client.get(f"/api/strategy/sets/kline?code=110078&day={day}&source=replay").json()
    assert kline["ok"] and kline["name"] == "复盘测试转债" and len(kline["times"]) == 48
    assert kline["times"][0].endswith("09:35:00") and kline["times"][-1].endswith("15:00:00")
    assert len(kline["ohlc"]) == len(kline["volume"]) == 48 and len(kline["ohlc"][0]) == 4
    assert set(kline["indicators"]) == {"ma5", "ma10", "ma20", "dif", "dea", "hist", "kdj_k", "kdj_d", "kdj_j", "rsi"}
    assert all(len(values) == 48 for values in kline["indicators"].values())
    assert all(v is not None for v in kline["indicators"]["kdj_j"])       # KDJ 从首根起就有值
    assert kline["trades"] == [] and kline["marks"] == [] and kline["in_pool"] is None

    base = replace(presets.preset("rs_node_kdj"), strategy_id="rs_t_api_review", name="复盘接口测试集")
    version = rs_store.save_version(base, actor="test", reason="v1")["version"]
    rs_store.save_review(day, "rs_t_api_review", version, {
        "day": day, "strategy_id": "rs_t_api_review", "version": version,
        "marks": [{"code": "110078", "day": day, "at": f"{day} 10:00:00", "price": 130.0,
                   "kind": "missed_buy_uncovered", "text": "应买未买·规则未覆盖 +1.00%"},
                  {"code": "110078", "day": "2020-01-01", "at": "2020-01-01 10:00:00", "price": 1.0,
                   "kind": "missed_sell_peak", "text": "别的日子"}]})
    rs_store.record_events([{"event_type": "pool", "strategy_id": "rs_t_api_review", "version": version,
                             "occurred_at": f"{day} 09:45:00", "day": day, "detail": {"codes": ["110078"]}}], "paper")
    got = client.get("/api/strategy/sets/review?strategy_id=rs_t_api_review").json()
    assert got["review"]["strategy_id"] == "rs_t_api_review" and got["review"]["version"] == version
    assert {"strategy_id", "version", "day"} <= set(got["available"][0])
    assert client.get(f"/api/strategy/sets/review?strategy_id=rs_t_api_review&version={version}&day={day}"
                      ).json()["review"]["day"] == day
    marked = client.get(f"/api/strategy/sets/kline?code=110078&day={day}&strategy_id=rs_t_api_review"
                        f"&version={version}&source=paper").json()
    assert [m["kind"] for m in marked["marks"]] == ["missed_buy_uncovered"]   # 只取当日该券的标点
    assert marked["marks"][0]["at"] == f"{day} 10:00:00" and marked["in_pool"] is True
    assert client.get("/api/strategy/sets/kline?code=110078&day=2020-01-02&source=paper").status_code == 400

    # 迭代任务：只重算复盘；单飞；结果可在时间线读到
    data = make_code_data(("110078",), days=8)
    replay_days = sorted({str(d)[:10] for d in data["110078"].frame["day"]})
    accepted = evolution.run(["rs_t_api_review"], trigger="test", iterate=False, dataset=data, days=replay_days)
    assert accepted["running"] is True and accepted["iterate"] is False
    with pytest.raises(ValueError):
        evolution.run(trigger="test", iterate=False, dataset=data, days=replay_days)
    final = evolution.wait(timeout=300)
    assert final["running"] is False and final["phase"] == "done", final
    timeline = client.get("/api/strategy/sets/iterations?strategy_id=rs_t_api_review").json()
    assert timeline["iterations"][0]["decision"] == "review_only" and timeline["iterations"][0]["candidates"] == []
    assert client.get(f"/api/strategy/sets/iterations/{timeline['iterations'][0]['iteration_id']}"
                      ).json()["decision"] == "review_only"
    detail = client.get(f"/api/strategy/sets/review?strategy_id=rs_t_api_review&version={version}").json()["review"]
    assert {"losses", "missed_buys", "missed_sells", "marks", "summary"} <= set(detail)
