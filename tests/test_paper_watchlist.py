import sqlite3

import pytest
import pandas as pd

from stock_analysis import paper_watchlist, indicators


def test_replace_watchlist_requires_exactly_ten_unique_codes():
    with pytest.raises(ValueError, match="恰好选择10只"):
        paper_watchlist.replace_watchlist(["123001"] * 9)


def test_replace_watchlist_persists_ten_codes(monkeypatch, tmp_path):
    db_path = tmp_path / "paper-watchlist.db"

    def connect():
        return sqlite3.connect(str(db_path))

    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    codes = [f"123{i:03d}" for i in range(10)]
    result = paper_watchlist.replace_watchlist(codes)
    assert result["configured"] is True
    assert result["codes"] == codes
    assert len(result["items"]) == 10


def test_replace_watchlist_rejects_duplicates():
    codes = [f"123{i:03d}" for i in range(9)] + ["123000"]
    with pytest.raises(ValueError, match="重复"):
        paper_watchlist.replace_watchlist(codes)



def test_rank_watchlist_candidates_returns_explainable_top_ten(monkeypatch, tmp_path):
    db_path = tmp_path / "candidate-ranking.db"

    def connect():
        conn = sqlite3.connect(str(db_path))
        conn.execute("""CREATE TABLE IF NOT EXISTS bond_profile(
            code TEXT PRIMARY KEY, status TEXT, expire_date TEXT, rating TEXT)""")
        for index in range(12):
            conn.execute(
                "INSERT OR REPLACE INTO bond_profile(code,status,expire_date,rating) VALUES(?,?,?,?)",
                (f"123{index:03d}", "active", "2027-12-31", "AA"),
            )
        # 必须显式 commit：sqlite3 的 INSERT 隐式开启事务，未提交的数据只对
        # 当前连接可见。本用例后半段（绿区闸门）会再次调用 connect() 新建连接，
        # 前一个连接被 GC 时回滚，档案表变空 → 候选被「缺少债券档案」抢先排除，
        # 根本走不到 MACD 绿区闸门断言（2026-12-03 修复远程 fixture 此疏漏）。
        conn.commit()
        return conn

    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    def bars(asset, code, period, limit=30):
        return pd.DataFrame({
            "datetime": pd.date_range("2026-12-02 10:00:00", periods=120, freq="5min"),
            "open": [100 + i * 0.01 for i in range(120)],
            "high": [101 + i * 0.01 for i in range(120)],
            "low": [99 + i * 0.01 for i in range(120)],
            "close": [100 + i * 0.01 for i in range(120)],
            "volume": [100 + i * 5 for i in range(120)],
        })
    monkeypatch.setattr(paper_watchlist.store, "load_minute_page", bars)
    rows = []
    for index in range(12):
        rows.append({
            "code": f"123{index:03d}", "name": f"转债{index}",
            "price": 110.0, "amount": 30_000_000 + index * 1_000_000,
            "premium": 10.0 + index, "chg_pct": 1.0,
            "stock_code": f"300{index:03d}", "stock_chg": 2.0,
        })
    result = paper_watchlist.rank_watchlist_candidates(pd.DataFrame(rows))
    assert len(result["selected"]) == 10
    assert result["selected"] == [item["code"] for item in result["candidates"][:10]]
    assert result["candidates"][0]["score"] > 0
    assert "score_parts" in result["candidates"][0]
    assert result["candidates"][0]["reasons"]
    assert "kdj_15m" in result["candidates"][0]["score_parts"]
    assert "macd_acceleration_15m" in result["candidates"][0]["score_parts"]
    assert "macd_5m" in result["candidates"][0]["score_parts"]
    assert "stock_linkage_15m" in result["candidates"][0]["score_parts"]
    assert result["candidates"][0]["kdj_j_15m"] is not None
    assert result["candidates"][0]["macd_zone_15m"] == "red"
    assert result["candidates"][0]["macd_hist_15m"] > 0
    assert result["candidates"][0]["macd_zone_5m"] == "red"
    assert result["candidates"][0]["stock_return_15m"] is not None
    assert result["candidates"][0]["stock_linkage"] == "bond_stock_both_up"
    assert result["rule_version"] == "paper_watchlist_score_v3_macd_acceleration_multiframe_stock_link"

    # 相同流动性与其他快照条件下，15m MACD 进入绿区必须被硬性排除。
    green_bars = bars("bond", "123000", "5").copy()
    original = green_bars.copy()
    green_bars["open"] = 300 - original["open"]
    green_bars["close"] = 300 - original["close"]
    green_bars["high"] = 300 - original["low"]
    green_bars["low"] = 300 - original["high"]
    monkeypatch.setattr(paper_watchlist.store, "load_minute_page",
                        lambda *args, **kwargs: green_bars.copy())
    monkeypatch.setattr(
        indicators, "macd",
        lambda closes: pd.DataFrame({"hist": [-0.1] * len(closes)}, index=closes.index),
    )
    weak = paper_watchlist.rank_watchlist_candidates(pd.DataFrame(rows[:1]))
    assert weak["selected"] == []
    assert any("15分钟MACD处于绿区" in reason for reason in weak["excluded"][0]["reasons"])


def test_rank_watchlist_candidates_excludes_missing_stock_and_insufficient_bars(monkeypatch, tmp_path):
    db_path = tmp_path / "candidate-exclude.db"
    def connect():
        conn = sqlite3.connect(str(db_path))
        conn.execute("""CREATE TABLE IF NOT EXISTS bond_profile(
            code TEXT PRIMARY KEY, status TEXT, expire_date TEXT, rating TEXT)""")
        return conn
    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    monkeypatch.setattr(paper_watchlist.store, "load_minute_page",
                        lambda *args, **kwargs: pd.DataFrame())
    spot = pd.DataFrame([{
        "code": "123001", "name": "样例转债", "price": 110,
        "amount": 50_000_000, "premium": 10, "chg_pct": 1,
        "stock_code": "", "stock_chg": None,
    }])
    result = paper_watchlist.rank_watchlist_candidates(spot)
    assert result["selected"] == []
    assert result["excluded_count"] == 1
    assert any("正股代码/涨跌幅缺失" in reason for reason in result["excluded"][0]["reasons"])


def test_replace_watchlist_persists_selection_snapshot_and_history(monkeypatch, tmp_path):
    import json

    db_path = tmp_path / "paper-watchlist-snapshot.db"

    def connect():
        return sqlite3.connect(str(db_path))

    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    codes = [f"123{i:03d}" for i in range(10)]
    items = [
        {"code": code, "score": 80 - index, "price": 110 + index,
         "macd_zone_15m": "red", "reasons": ["15分钟MACD红区", "正股同步走强"]}
        for index, code in enumerate(codes)
    ]
    saved = paper_watchlist.replace_watchlist(
        codes, items=items, rule_version="watchlist_test_v1",
        as_of="2026-12-03T10:00:00+08:00",
    )
    assert saved["configured"] is True
    assert saved["latest_snapshot"]["rule_version"] == "watchlist_test_v1"
    assert saved["latest_snapshot"]["selected_count"] == 10
    assert len(saved["latest_snapshot"]["items"]) == 10
    assert saved["latest_snapshot"]["items"][0]["detail"]["macd_zone_15m"] == "red"

    history = paper_watchlist.list_watchlist_history()
    assert len(history["runs"]) == 1
    run_id = history["runs"][0]["run_id"]
    rows = connect().execute(
        "SELECT code,score,snapshot_json FROM paper_monitor_watchlist_snapshot "
        "WHERE run_id=? ORDER BY sort_order", (run_id,)
    ).fetchall()
    assert len(rows) == 10
    assert rows[0][0] == codes[0]
    assert rows[0][1] == 80
    assert json.loads(rows[0][2])["macd_zone_15m"] == "red"

def test_rolling_watchlist_review_aggregates_rule_version_and_sample_confidence(monkeypatch, tmp_path):
    db_path = tmp_path / "watchlist-rolling.db"
    monkeypatch.setattr(paper_watchlist.store, "connect",
                        lambda: sqlite3.connect(str(db_path)))
    codes = [f"123{i:03d}" for i in range(10)]
    first = paper_watchlist.replace_watchlist(
        codes, items=[{"code": code, "score": 90-index, "price": 100}
                      for index, code in enumerate(codes)],
        rule_version="score-v3", as_of="2026-12-01T02:00:00+00:00",
    )["latest_snapshot"]["run_id"]
    second = paper_watchlist.replace_watchlist(
        codes, items=[{"code": code, "score": 90-index, "price": 100}
                      for index, code in enumerate(codes)],
        rule_version="score-v3", as_of="2026-12-02T02:00:00+00:00",
    )["latest_snapshot"]["run_id"]
    def fake_review(run_id, candidate_limit=200):
        values = ([{"selected": True, "return_240m_pct": 1.0} for _ in range(15)]
                  + [{"selected": False, "return_240m_pct": 0.0} for _ in range(15)])
        return {"candidates": values, "reviewed_count": 30, "candidate_count": 30}
    monkeypatch.setattr(paper_watchlist, "review_watchlist_run", fake_review)

    result = paper_watchlist.review_watchlist_history(limit=2, candidate_limit=30)
    summary = result["rule_versions"][0]
    assert len(result["runs"]) == 2
    assert summary["rule_version"] == "score-v3"
    assert summary["selected_sample_count"] == 30
    assert summary["rejected_sample_count"] == 30
    assert summary["selection_edge_240m_pct"] == 1.0
    assert summary["minimum_samples_met"] is True
    assert summary["interpretation"] == "观察样本中入选组优于落选组"


def test_watchlist_review_compares_selected_and_rejected_candidates(monkeypatch, tmp_path):
    db_path = tmp_path / "watchlist-review.db"
    def connect():
        return sqlite3.connect(str(db_path))
    monkeypatch.setattr(paper_watchlist.store, "connect", connect)
    codes = [f"123{i:03d}" for i in range(10)]
    items = [
        {"code": code, "score": 90-index, "price": 110.0,
         "selected": True, "rank_order": index+1, "reasons": ["selected"]}
        for index, code in enumerate(codes)
    ]
    items.append({"code": "128001", "score": 20, "price": 110.0,
                  "selected": False, "reasons": ["low score"]})
    saved = paper_watchlist.replace_watchlist(
        codes, items=items, rule_version="review_test_v1",
        as_of="2026-12-03T10:00:00+08:00",
    )
    run_id = saved["latest_snapshot"]["run_id"]
    bars = pd.DataFrame({
        "datetime": pd.date_range("2026-12-03 10:15:00", periods=16, freq="15min"),
        "close": [111.0 + index * 0.1 for index in range(16)],
    })
    monkeypatch.setattr(paper_watchlist.store, "load_minute_page",
                        lambda *args, **kwargs: bars.copy())

    review = paper_watchlist.review_watchlist_run(run_id)
    assert review["candidate_count"] == 11
    assert review["reviewed_count"] == 11
    assert review["selected_average_240m_pct"] is not None
    assert review["rejected_average_240m_pct"] is not None
    assert review["selected_positive_ratio"] == 1.0
    rejected = next(item for item in review["candidates"] if item["code"] == "128001")
    assert rejected["selected"] is False
    assert rejected["reason"] == "low score"
    assert rejected["return_240m_pct"] is not None
    bounded = paper_watchlist.review_watchlist_run(run_id, candidate_limit=10)
    assert bounded["candidate_count"] == 11
    assert bounded["review_sample_count"] == 10
    assert bounded["candidate_review_limit"] == 10




def test_rank_watchlist_candidates_keeps_full_universe_beyond_legacy_sixty_cap(monkeypatch):
    import sqlite3
    from datetime import datetime, timezone
    import pandas as pd
    from stock_analysis import paper_watchlist, store

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE bond_profile(code TEXT,status TEXT,expire_date TEXT,rating TEXT)")
    monkeypatch.setattr(store, "connect", lambda: conn)
    monkeypatch.setattr(
        store, "_exchange_local_datetime",
        lambda: datetime(2026, 12, 14, 9, 45, tzinfo=timezone.utc),
    )
    spot = pd.DataFrame([{
        "code": f"{index:06d}", "name": f"bond-{index}",
        "price": 200.0, "amount": 1_000_000.0, "premium": 50.0,
        "chg_pct": 99.0, "stock_code": "", "stock_chg": None,
    } for index in range(1, 76)])
    result = paper_watchlist.rank_watchlist_candidates(spot, limit=1000)
    assert len(result["excluded"]) == 75
    assert result["candidate_count"] == 0
    conn.close()
