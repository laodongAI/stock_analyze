# -*- coding: utf-8 -*-
"""策略集回测任务：单飞、结果落库、同步写入既有回测实验表、无数据时明确失败。"""
from __future__ import annotations

import pytest

from rs_helpers import make_code_data
from stock_analysis import store
from stock_analysis import strategy_set_backtest as job
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_store as rs_store


def test_job_replays_dataset_and_persists_results():
    presets.ensure_presets()
    data = make_code_data(("110001", "110002", "110003"), days=12)
    days = sorted({str(d)[:10] for d in data["110001"].frame["day"]})
    # 显式固定 v1：其它测试会给内置策略集追加版本并改主力，不能依赖"当前主力恰好是v1"
    pinned = {p.strategy_id: 1 for p in presets.PRESETS}
    status = job.run(dataset=data, days=days, trigger="test", save=True, versions=pinned,
                     dataset_info={"days": days, "universe": 3, "loaded": 3, "with_stock": 3,
                                   "skipped": [], "untrusted_bars": 0, "bars": 0})
    assert status["running"] is True and status["phase"] == "queued" and status["run_id"]
    with pytest.raises(ValueError):                                   # 单飞：运行中拒绝再次启动
        job.run(dataset=data, days=days)
    final = job.wait(timeout=180)
    assert final["running"] is False and final["phase"] == "done", final
    assert final["done"] == final["total"] > 0
    record = job.result()
    assert record["run_id"] == final["run_id"] and record["bar_minutes"] == 5
    results = record["results"]
    assert [s["strategy_id"] for s in results["sets"]] == [p.strategy_id for p in presets.PRESETS]
    assert all(s["version"] == 1 and s["metrics"]["trades"] == len(s["trades"]) for s in results["sets"])
    assert all(t["stages"] == [] or "reason" not in t["stages"][0] for s in results["sets"] for t in s["trades"])
    assert results["dataset"]["loaded"] == 3 and results["trigger"] == "test"
    assert results["definitions"]["rs_node_kdj"]["rules"]["vol_ratio_min"] == 1.25
    assert results["definitions"]["rs_growth_sync"]["version"] == 1
    assert sum(len(s["trades"]) for s in results["sets"]) > 0
    assert rs_store.latest_backtest("rs_node_kdj", 1)["strategy_id"] == "rs_node_kdj"
    rows = store.connect().execute(
        "SELECT strategy FROM backtest_run WHERE kind='rule_set'").fetchall()
    assert any(r[0].startswith("rs_growth_sync@v1") for r in rows)   # 策略研究中心可见


def test_job_fails_cleanly_without_local_data(monkeypatch):
    from stock_analysis import strategy_set_data

    # 测试进程共用临时库，别的用例会写入行情：这里直接把"本地有哪些交易日"置空来模拟没有沉淀
    monkeypatch.setattr(strategy_set_data, "window_days", lambda count=30, asset="bond": [])
    job.run(window_days=30, trigger="test", save=True)          # 失败得很快，不断言"运行中"这个瞬态
    final = job.wait(timeout=120)
    assert final["running"] is False and final["phase"] == "failed"
    assert final["error"]
    assert "回放数据集为空" in final["error"] or "没有已收盘" in final["error"]
    assert job.result(run_id=final["run_id"]) is None                # 失败任务不落结果
