# -*- coding: utf-8 -*-
"""收盘自动选券快照：必须使用新鲜沉淀行情，四种模式分别留档。"""
from stock_analysis import macro, market_sync


def test_post_close_capture_saves_all_profiles(monkeypatch):
    saved = []
    state = {"as_of": "2026-11-17", "trend": "neutral"}
    monkeypatch.setattr(market_sync.store, "snapshot_age", lambda name: 60)
    monkeypatch.setattr(market_sync.store, "save_selection_snapshot",
                        lambda **kwargs: saved.append(kwargs) or True)
    monkeypatch.setattr(macro, "macro_snapshot", lambda: state)
    monkeypatch.setattr(macro, "select_bonds", lambda top_n, macro, profile: {
        "as_of": "2026-11-17", "macro": macro, "weights": {"value": 0.2},
        "rows": [{"code": "110001", "score": 80.0}],
    })

    count = market_sync.MarketTickSync()._capture_post_close_selection_snapshots("2026-11-17")

    assert count == 4
    assert {item["profile"] for item in saved} == {
        "adaptive", "value", "defensive", "momentum"}
    assert all(item["capture_phase"] == "post_close" for item in saved)
    assert all(item["snapshot_date"] == "2026-11-17" for item in saved)


def test_post_close_capture_skips_stale_comparison_snapshot(monkeypatch):
    monkeypatch.setattr(market_sync.store, "snapshot_age", lambda name: 37 * 3600)
    monkeypatch.setattr(macro, "macro_snapshot",
                        lambda: (_ for _ in ()).throw(AssertionError("must not read macro")))

    count = market_sync.MarketTickSync()._capture_post_close_selection_snapshots("2026-11-17")

    assert count == 0
