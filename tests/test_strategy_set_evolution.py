# -*- coding: utf-8 -*-
"""策略集自动迭代：候选有界单步、护栏拒绝过拟合、版本只追加且只进模拟、实测晋升/淘汰、后台任务单飞。"""
from __future__ import annotations

from dataclasses import replace

import pytest

from rs_helpers import make_code_data
from stock_analysis import store
from stock_analysis import strategy_set_evolution as E
from stock_analysis.strategy_set_evolution import in_bounds
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_store as rs_store


def _review(**override) -> dict:
    base = {
        "losses": {"trades": 30, "pnl": -3000, "causes": [
            {"cause": "stock_weak", "label": "正股走弱", "trades": 12, "primary": 6, "pnl": -1200, "avg_ret": -0.001},
            {"cause": "missed_sell", "label": "应卖未卖", "trades": 9, "primary": 5, "pnl": -900, "avg_ret": -0.001},
            {"cause": "kdj_not_bottom", "label": "KDJ未真正见底", "trades": 7, "primary": 4, "pnl": -700,
             "avg_ret": -0.001}]},
        "missed_buys": {"blocked": {"count": 0, "by_category": []},
                        "uncovered": {"count": 20, "by_condition": [
                            {"key": "vol_ok", "label": "反弹放量", "count": 20, "only_missing": 6,
                             "samples": {"c15_vr": 1.1, "vr5": 1.2}},
                            {"key": "kdj_near_bottom", "label": "15分钟KDJ接近底部", "count": 14, "only_missing": 4,
                             "samples": {"j15l": 28.0, "k15l": 40.0}}]}},
        "missed_sells": {"count": 9, "avg_gap": 0.02, "too_fast": 7, "tp_gain": 5000.0,
                         "by_condition": [{"key": "break_prev_low", "label": "跌破前一根5分钟最低点", "count": 4},
                                          {"key": "kdj_top_turn", "label": "15分钟KDJ高位拐头", "count": 3,
                                           "j15l": 76.0}]},
    }
    base.update(override)
    return base


def _touched(proposal: dict) -> set[tuple[str, object]]:
    return {(c.changes[0]["param"], c.changes[0]["to"]) for c in proposal["candidates"]}


def test_split_days_uses_two_thirds_train():
    train, test = E.split_days([f"2026-11-{d:02d}" for d in range(1, 31)])
    assert len(train) == 20 and len(test) == 10 and max(train) < min(test)
    train, test = E.split_days([f"d{i}" for i in range(12)])
    assert len(train) == 8 and len(test) == 4


def test_window_stats_by_open_day_and_equity_curve():
    d1, d2 = "2026-10-05", "2026-10-06"
    item = {"trades": [{"day": d1, "pnl": 100.0, "ret": 0.001, "entry_fee": 1, "exit_fee": 1},
                       {"day": d2, "pnl": -50.0, "ret": -0.001, "entry_fee": 1, "exit_fee": 1},
                       {"day": d2, "pnl": 30.0, "ret": 0.001, "entry_fee": 1, "exit_fee": 1}],
            "equity": [{"dt": f"{d1} 10:00:00", "equity": 1_000_000.0}, {"dt": f"{d1} 15:00:00", "equity": 1_001_000.0},
                       {"dt": f"{d2} 10:00:00", "equity": 1_000_000.0}, {"dt": f"{d2} 15:00:00", "equity": 1_000_980.0}]}
    first = E.window_stats(item, {d1})
    second = E.window_stats(item, {d2})
    whole = E.window_stats(item, {d1, d2})
    assert first["trades"] == 1 and first["pnl"] == 100.0 and first["max_drawdown"] == 0.0
    assert second["trades"] == 2 and second["pnl"] == -20.0 and second["wins"] == 1
    assert second["max_drawdown"] == 0.0                               # 回撤按窗口内自身的权益高点计算
    assert whole["max_drawdown"] == pytest.approx(1000.0 / 1_001_000.0)   # 高点 1,001,000 → 低点 1,000,000
    assert E.window_stats(item, set())["trades"] == 0


def test_propose_is_attribution_driven_single_step_and_in_bounds():
    proposal = E.propose(presets.preset("rs_node_kdj"), _review())
    touched = _touched(proposal)
    assert {("require_stock_entry", True), ("j_bottom", 20.0), ("j_decel", 35.0), ("take_profit_pct", 0.01),
            ("j_top", 75.0), ("require_break_prev_low", False), ("vol_ratio_min", 1.1), ("j_bottom", 30.0)} <= touched
    assert len(proposal["candidates"]) <= E.GUARD["max_candidates"]
    parent = presets.preset("rs_node_kdj").rules
    for cand in proposal["candidates"]:
        assert len(cand.changes) <= 2 and cand.evidence and cand.rules.digest() != parent.digest()
        for change in cand.changes:
            assert in_bounds(change["param"], change["to"])
            assert E._plain(getattr(parent, change["param"])) == change["from"]
    evidence = {c.changes[0]["param"]: c.evidence for c in proposal["candidates"]}
    assert "正股走弱" in evidence["require_stock_entry"] and "来不及" in evidence["take_profit_pct"]
    assert "量比中位数1.10" in evidence["vol_ratio_min"] and "J中位数28.0" in evidence["j_bottom"]
    assert "下调一档到75即可满足" in evidence["j_top"]
    # 顶部区域 J 离阈值太远：下调一档也够不着，不提候选，只在备注里说明
    far = E.propose(presets.preset("rs_node_kdj"), _review(missed_sells={
        "count": 9, "avg_gap": 0.02, "too_fast": 7, "tp_gain": 5000.0,
        "by_condition": [{"key": "kdj_top_turn", "label": "15分钟KDJ高位拐头", "count": 5, "j15l": 40.0}]}))
    assert ("j_top", 75.0) not in _touched(far) and any("够不着" in note for note in far["notes"])


def test_propose_never_relaxes_the_red_gate_but_may_tune_volume_gate():
    blocked = {"count": 60, "by_category": [{"category": "gate", "label": "门禁", "count": 60}]}
    uncovered = {"count": 5, "by_condition": [{"key": "gate_ok", "label": "门禁放行", "count": 5, "only_missing": 0,
                                               "samples": {"idx_vr15": 1.05}}]}
    review = _review(missed_buys={"blocked": blocked, "uncovered": uncovered})
    red = E.propose(presets.preset("rs_node_kdj"), review)          # gate_mode=red：硬规则
    assert not {p for p, _ in _touched(red)} & {"gate_mode", "gate_vol_ratio"}
    assert any("硬规则" in note for note in red["notes"])
    volume = E.propose(presets.preset("rs_growth_sync"), review)    # gate_mode=red_volume：可调
    assert {("gate_vol_ratio", 1.0), ("gate_mode", "red")} <= _touched(volume)


def test_propose_skips_when_one_step_cannot_reach_the_missed_samples():
    uncovered = {"count": 9, "by_condition": [{"key": "vol_ok", "label": "反弹放量", "count": 9, "only_missing": 5,
                                               "samples": {"c15_vr": 0.9}}]}
    proposal = E.propose(presets.preset("rs_node_kdj"), _review(missed_buys={"blocked": {"count": 0, "by_category": []},
                                                                            "uncovered": uncovered}))
    assert ("vol_ratio_min", 1.1) not in _touched(proposal)
    assert any("仍覆盖不到" in note for note in proposal["notes"])


def test_propose_respects_bounds_and_adds_exploratory_candidates():
    tuned = presets.preset("rs_node_kdj").with_rules(
        presets.preset("rs_node_kdj").rules.with_overrides(j_bottom=35.0, require_stock_entry=True, take_profit_pct=0.02))
    with pytest.raises(ValueError):                                   # 已在上界，不能再上调
        E._step_value(tuned.rules, "j_bottom", 1)
    proposal = E.propose(tuned, _review(losses={"trades": 0, "pnl": 0, "causes": []},
                                        missed_sells={"count": 0, "avg_gap": 0, "too_fast": 0, "tp_gain": 0,
                                                      "by_condition": []}))
    assert 4 <= len(proposal["candidates"]) <= 6                      # 归因无方向 → 少量探索性候选
    assert all(len(c.changes) == 1 for c in proposal["candidates"])
    assert sum(c.target == "explore" for c in proposal["candidates"]) >= 4   # 归因无方向 → 少量探索性候选
    assert all(c.target in ("explore", "missed_buy") for c in proposal["candidates"])
    assert ("j_bottom", 30.0) in _touched(proposal) and ("j_bottom", 40.0) not in _touched(proposal)
    assert ("vol_ratio_min", 1.1) in _touched(proposal) and ("vol_ratio_min", 1.4) in _touched(proposal)  # 一档=0.15


def test_guard_rows_reject_overfit_candidates():
    parent = {"train": {"trades": 30, "pnl": -100.0, "max_drawdown": 0.02},
              "test": {"trades": 12, "pnl": 500.0, "max_drawdown": 0.02}}
    change = [{"param": "j_bottom", "label": "底部J阈值", "from": 25.0, "to": 20.0, "from_text": "25", "to_text": "20"}]

    def check(test_trades=10, test_pnl=600.0, drawdown=0.02, train_trades=25, changes=change):
        train = {"trades": train_trades, "pnl": 0.0, "max_drawdown": 0.0}
        test = {"trades": test_trades, "pnl": test_pnl, "max_drawdown": drawdown}
        return {row["key"]: row["ok"] for row in E._guard_rows(parent, train, test, changes)}

    assert all(check().values()) and len(check()) == 5
    assert check(test_pnl=400.0)["test_beats_parent"] is False       # 只在训练期变好
    assert check(test_trades=5)["test_samples"] is False             # 检验期样本不足
    assert check(train_trades=10)["train_samples"] is False
    assert check(drawdown=0.035)["drawdown"] is False and check(drawdown=0.03)["drawdown"] is True
    assert check(changes=[{**change[0], "to": 60.0}])["in_bounds"] is False          # 参数越界
    assert E._cost_row({"pnl": -1.0, "trades": 10})["ok"] is False   # 成本翻倍后转亏
    assert E._cost_row({"pnl": 1.0, "trades": 10})["ok"] is True


def _fake_candidate_replay(monkeypatch, pnl_per_trade: float) -> None:
    """父版本走真实回放；候选回放的结果伪造成"每个交易日 5 笔固定盈亏"，用于确定性地驱动护栏与版本落库。"""
    real = E._replay

    def fake(dataset, days, sets, versions=None, *, cost_scale=1.0, sink=None):
        result = real(dataset, days, sets, versions, cost_scale=cost_scale, sink=sink)
        for key, item in result.items():
            if "#c" not in key:
                continue
            scale = 1.0 if cost_scale == 1.0 else 0.6
            item["trades"] = [{"trade_id": f"{key}-{d}-{n}", "day": d, "pnl": pnl_per_trade * scale,
                               "ret": pnl_per_trade / 100_000, "entry_fee": 1.0, "exit_fee": 1.0}
                              for d in days for n in range(5)]
            equity, curve = 1_000_000.0, []
            for day in days:
                equity += pnl_per_trade * scale * 5
                curve.append({"dt": f"{day} 15:00:00", "equity": equity})
            item["equity"] = curve
        return result

    monkeypatch.setattr(E, "_replay", fake)


def _patched_proposal(monkeypatch, strategy_set) -> E.Candidate:
    rules = strategy_set.rules.with_overrides(vol_ratio_min=1.4)
    cand = E.Candidate(rules=rules, changes=[{"param": "vol_ratio_min", "label": "反弹放量门槛", "from": 1.25, "to": 1.4,
                                              "from_text": "1.25", "to_text": "1.4"}],
                       evidence="测试候选", target="explore", key=rules.digest())
    monkeypatch.setattr(E, "propose", lambda _set, _review: {"candidates": [cand], "notes": []})
    return cand


def test_iterate_creates_version_only_when_all_guards_pass(monkeypatch):
    data = make_code_data(("110001", "110002", "110003"), days=12)
    days = sorted({str(d)[:10] for d in data["110001"].frame["day"]})
    strategy_set = replace(presets.preset("rs_node_kdj"), strategy_id="rs_t_iter", name="迭代测试集")
    v1 = rs_store.save_version(strategy_set, actor="test", reason="v1")["version"]
    monkeypatch.setitem(E.GUARD, "min_train_trades", 0)
    monkeypatch.setitem(E.GUARD, "min_test_trades", 0)
    cand = _patched_proposal(monkeypatch, strategy_set)

    _fake_candidate_replay(monkeypatch, pnl_per_trade=1000.0)
    record = E.iterate_strategy(data, days, strategy_set, v1, days[-1], trigger="test")
    assert record["decision"] == "new_version" and record["to_version"] == v1 + 1
    row = record["candidates"][0]
    assert all(check["ok"] for check in row["checks"]) and len(row["checks"]) == 6 and row["stress_test"]["pnl"] > 0
    created = rs_store.get_version("rs_t_iter", v1 + 1)
    assert created["origin"] == "evolution" and created["parent_version"] == v1
    assert created["definition"]["rules"]["vol_ratio_min"] == 1.4 and created["change_summary"] == cand.changes
    assert created["attribution"]["evidence"] == "测试候选" and created["attribution"]["trigger"] == "test"
    assert created["attribution"]["guards"] == row["checks"]
    config = rs_store.get_run_config("rs_t_iter", v1 + 1)
    assert config["paper_enabled"] is True and config["is_active"] is False      # 只进模拟，不当主力
    assert rs_store.get_run_config("rs_t_iter", v1)["is_active"] is False        # 原主力标记不被迭代改动
    review = rs_store.get_review(days[-1], "rs_t_iter", v1)
    assert review and {"losses", "missed_buys", "missed_sells", "marks"} <= set(review)
    assert rs_store.get_iteration(record["iteration_id"])["decision"] == "new_version"

    _fake_candidate_replay(monkeypatch, pnl_per_trade=-300.0)                     # 检验期亏得更多 → 拒绝
    rejected = E.iterate_strategy(data, days, strategy_set, v1 + 1, days[-1], trigger="test")
    assert rejected["decision"] == "no_candidate_passed" and rejected["to_version"] is None
    assert {c["key"] for c in rejected["candidates"][0]["checks"] if not c["ok"]} >= {"test_beats_parent"}
    assert rs_store.get_version("rs_t_iter")["version"] == v1 + 1                 # 版本只追加：没有新版本

    _fake_candidate_replay(monkeypatch, pnl_per_trade=1000.0)                     # 同一候选次日再次通过护栏
    again = E.iterate_strategy(data, days, strategy_set, v1, days[-1], trigger="test")
    assert again["decision"] == "duplicate_version" and again["to_version"] is None
    assert f"v{v1 + 1}" in again["note"] and "不重复生成" in again["note"]
    assert rs_store.get_version("rs_t_iter")["version"] == v1 + 1                 # 不生成重复的子版本


def test_iteration_pauses_when_too_many_versions_are_in_paper_validation():
    base = replace(presets.preset("rs_node_kdj"), strategy_id="rs_t_pending", name="名额测试集")
    rs_store.save_version(base, actor="test", reason="v1")
    for value in (1.3, 1.4, 1.5):
        version = rs_store.save_version(base.with_rules(base.rules.with_overrides(vol_ratio_min=value)),
                                        actor="evolution", reason="自动迭代", origin="evolution")["version"]
        rs_store.set_run_config("rs_t_pending", version, paper_enabled=True, is_active=False)
    assert E._existing_block("rs_t_pending", "digest-new")[0] == "pending_full"  # 3 个在实测，名额已满
    twin = rs_store.get_version("rs_t_pending", 3)["rules_digest"]
    assert E._existing_block("rs_t_pending", twin) == (
        "duplicate_version", "同样的参数组合已存在：v3（正在模拟实测），不重复生成")
    rs_store.set_run_config("rs_t_pending", 2, paper_enabled=False)              # 淘汰一个后腾出名额
    assert E._existing_block("rs_t_pending", "digest-new") == ("", "")


def test_iterate_records_insufficient_samples_without_replaying_candidates(monkeypatch):
    data = make_code_data(("110001",), days=12)
    days = sorted({str(d)[:10] for d in data["110001"].frame["day"]})
    strategy_set = replace(presets.preset("rs_node_kdj"), strategy_id="rs_t_sample", name="样本测试集")
    v1 = rs_store.save_version(strategy_set, actor="test", reason="v1")["version"]
    _patched_proposal(monkeypatch, strategy_set)
    monkeypatch.setitem(E.GUARD, "min_test_trades", 10_000)

    real = E._replay

    def no_candidates(dataset, days, sets, versions=None, *, cost_scale=1.0, sink=None):
        assert not any("#c" in s.strategy_id for s in sets), "父版本样本不足时不应回放候选"
        return real(dataset, days, sets, versions, cost_scale=cost_scale, sink=sink)

    monkeypatch.setattr(E, "_replay", no_candidates)
    record = E.iterate_strategy(data, days, strategy_set, v1, days[-1], trigger="auto")
    row = record["candidates"][0]
    assert record["decision"] == "insufficient_samples" and row["checks"] == [] and row["passed"] is False
    assert "train" not in row and "样本不足" in record["note"]
    assert record["iteration_id"] == f"{days[-1]}-rs_t_sample-v{v1}"
    assert rs_store.get_review(days[-1], "rs_t_sample", v1) is not None          # 复盘照常落库


def test_review_only_mode_never_touches_versions():
    data = make_code_data(("110001",), days=12)
    days = sorted({str(d)[:10] for d in data["110001"].frame["day"]})
    strategy_set = replace(presets.preset("rs_node_kdj"), strategy_id="rs_t_review", name="复盘测试集")
    v1 = rs_store.save_version(strategy_set, actor="test", reason="v1")["version"]
    record = E.iterate_strategy(data, days, strategy_set, v1, days[-1], trigger="test", iterate=False)
    assert record["decision"] == "review_only" and record["candidates"] == []
    assert rs_store.get_version("rs_t_review")["version"] == v1
    assert rs_store.get_run_config("rs_t_review", v1)["paper_enabled"] is False


def _paper_trade(strategy_id: str, version: int, day: str, pnl: float, n: int) -> None:
    for k in range(n):
        rs_store.record_trade(
            {"trade_id": f"p-{strategy_id}-{version}-{day}-{k}", "strategy_id": strategy_id, "version": version,
             "code": "110001", "entry_at": f"{day} 10:00:00", "exit_at": f"{day} 10:30:00", "entry_price": 100.0,
             "exit_price": 100.0 + pnl / 1000, "quantity": 1000, "pnl": pnl, "ret": pnl / 100_000,
             "entry_fee": 1.0, "exit_fee": 1.0, "bars_held": 6, "exit_reason": "规则卖点", "entry_reason": "试探",
             "stages": [], "day": day}, "paper")


def test_promote_pending_promotes_matches_and_expires():
    base = replace(presets.preset("rs_ma_breakout"), strategy_id="rs_t_promote", name="晋升测试集")
    parent = rs_store.save_version(base, actor="test", reason="v1")["version"]
    child = rs_store.save_version(base.with_rules(base.rules.with_overrides(vol_ratio_min=1.4)), actor="evolution",
                                  reason="自动迭代", origin="evolution", parent_version=parent)["version"]
    rs_store.set_run_config("rs_t_promote", parent, is_active=True, paper_enabled=True)
    rs_store.set_run_config("rs_t_promote", child, paper_enabled=True, is_active=False)
    assert E.promote_pending(today="2026-10-20") == []                         # 样本不够、也没到期：不动

    for n, day in enumerate(("2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16")):
        _paper_trade("rs_t_promote", child, day, 60.0, 3)
        _paper_trade("rs_t_promote", parent, day, 10.0, 3)
    done = E.promote_pending(today="2026-10-20")
    assert [r["decision"] for r in done] == ["promoted_by_paper"] and done[0]["to_version"] == child
    assert done[0]["attribution"]["child"]["pnl"] == 720.0 and done[0]["attribution"]["parent"]["pnl"] == 120.0
    assert rs_store.get_run_config("rs_t_promote", child)["is_active"] is True
    assert rs_store.get_run_config("rs_t_promote", parent)["paper_enabled"] is False   # 父版本停止模拟
    assert rs_store.get_iteration(done[0]["iteration_id"])["decision"] == "promoted_by_paper"
    assert E.promote_pending(today="2026-10-21") == []                           # 已是主力，不再处理

    # 到期仍未达标：自动停用模拟并记录
    loser = rs_store.save_version(base.with_rules(base.rules.with_overrides(vol_ratio_min=1.7)), actor="evolution",
                                  reason="自动迭代", origin="evolution", parent_version=child)["version"]
    rs_store.set_run_config("rs_t_promote", loser, paper_enabled=True, is_active=False)
    with store.connect() as conn:                                     # 把创建时间拨回 12 个工作日之前
        conn.execute("UPDATE rs_strategy_version SET created_at='2026-09-25 15:20:00' WHERE strategy_id=? AND version=?",
                     ("rs_t_promote", loser))
    expired = E.promote_pending(today="2026-10-20")
    assert [r["decision"] for r in expired] == ["paper_failed"] and expired[0]["to_version"] == loser
    assert expired[0]["attribution"]["elapsed_days"] >= E.PROMOTION["expire_days"]
    assert rs_store.get_run_config("rs_t_promote", loser)["paper_enabled"] is False
    assert rs_store.get_run_config("rs_t_promote", child)["is_active"] is True        # 主力不受影响


def test_job_is_single_flight_and_review_only():
    data = make_code_data(("110001", "110002"), days=12)
    days = sorted({str(d)[:10] for d in data["110001"].frame["day"]})
    status = E.run(["rs_node_kdj", "rs_ma_breakout"], trigger="test", iterate=False, dataset=data, days=days)
    assert status["running"] is True and status["phase"] == "queued" and status["total"] == 0
    with pytest.raises(ValueError):
        E.run(["rs_node_kdj"], trigger="test", iterate=False, dataset=data, days=days)
    final = E.wait(timeout=600)
    assert final["running"] is False and final["phase"] == "done", final
    assert [r["strategy_id"] for r in final["results"]] == ["rs_node_kdj", "rs_ma_breakout"]
    assert all(r["decision"] == "review_only" for r in final["results"]) and final["done"] == 2
    reviews = {(r["strategy_id"], r["version"]) for r in rs_store.list_reviews()}
    assert all((r["strategy_id"], r["from_version"]) in reviews for r in final["results"])
    assert final["thread_alive"] is False and final["run_at"] == "15:20" and final["guards"]["cost_scale"] == 2.0
    assert E.start_thread() is True and E.start_thread() is False and E.status()["thread_alive"] is True
    assert E.stop_thread(timeout=5.0) is True and E.status()["thread_alive"] is False
