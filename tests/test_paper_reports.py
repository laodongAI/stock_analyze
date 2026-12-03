import sqlite3
from datetime import datetime, timezone

from stock_analysis import fusion_live, paper_reports


def _memory_store(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    monkeypatch.setattr(fusion_live.store, "load_minute_page",
                        lambda *args, **kwargs: __import__("pandas").DataFrame())
    fusion_live.ensure_schema()
    return connection


def test_daily_report_groups_realized_pnl_by_bond_and_strategy_version(monkeypatch):
    connection = _memory_store(monkeypatch)
    today = datetime.now(timezone.utc).date().isoformat()
    for code, strategy, version, pnl in [
        ("123001", "mean-revert", 1, 120.0),
        ("123002", "mean-revert", 1, -40.0),
        ("123001", "momentum", 3, 80.0),
    ]:
        fusion_live.record_paper_event({
            "event_type": "exit", "code": code, "strategy_id": strategy,
            "strategy_version": version, "occurred_at": today + "T07:00:00+00:00",
            "market_regime": "bull", "pnl": pnl, "reason": "test exit",
        })
    report = paper_reports.generate_daily_report(today)
    assert report["trade_count"] == 3
    assert report["realized_pnl"] == 160.0
    assert report["win_rate"] == 0.6667
    assert report["return_pct"] is None
    assert report["return_note"]
    assert report["bond_contributions"][0]["code"] == "123001"
    assert {item["strategy_id"] for item in report["strategy_versions"]} == {
        "mean-revert", "momentum"
    }
    saved = paper_reports.get_daily_report(today)
    assert saved["realized_pnl"] == 160.0
    assert connection.execute(
        "SELECT COUNT(*) FROM fusion_paper_daily_report"
    ).fetchone()[0] == 1


def test_daily_report_requires_positive_capital_base(monkeypatch):
    _memory_store(monkeypatch)
    with __import__("pytest").raises(ValueError, match="资金基数"):
        paper_reports.generate_daily_report(capital_base=0)
