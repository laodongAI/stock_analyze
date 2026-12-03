import sqlite3
from datetime import datetime, timezone

from stock_analysis import fusion_live, paper_methods, paper_reports, paper_watchlist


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


def test_daily_report_includes_realized_drawdown_and_execution_costs(monkeypatch):
    connection = _memory_store(monkeypatch)
    today = datetime.now(timezone.utc).date().isoformat()
    for index, pnl in enumerate((100.0, -40.0, 50.0)):
        fusion_live.record_paper_event({
            "event_type": "exit", "code": f"12300{index}",
            "strategy_id": "drawdown-demo", "strategy_version": 1,
            "occurred_at": today + f"T07:0{index}:00+00:00",
            "market_regime": "bull", "pnl": pnl, "reason": "test exit",
        })
    now = datetime.now(timezone.utc).isoformat()
    for index, (fee, slippage) in enumerate(((1.0, 0.001), (2.0, 0.001))):
        order_id = f"cost-order-{index}"
        connection.execute(
            """INSERT INTO fusion_paper_order
               (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
                signal_at,expires_at,requested_quantity,filled_quantity,status,
                side,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,'filled','BUY',?,?)""",
            (order_id, "drawdown-demo", 1, "123001", "bull", "baseline",
             now, now, 10, 10, now, now),
        )
        connection.execute(
            """INSERT INTO fusion_paper_fill
               (fill_id,order_id,bar_at,price,quantity,fee,slippage,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (f"cost-fill-{index}", order_id, today + f"T07:1{index}:00+00:00",
             100.0, 10, fee, slippage, now),
        )
    connection.commit()

    report = paper_reports.generate_daily_report(today, capital_base=1000)
    assert report["average_win"] == 75.0
    assert report["average_loss"] == -40.0
    assert report["realized_intraday_max_drawdown"] == 40.0
    assert report["realized_intraday_max_drawdown_pct"] == 4.0
    assert report["fees_total"] == 3.0
    assert report["estimated_slippage_cost"] == 2.0
    assert report["fill_count"] == 2


def test_record_equity_snapshots_persists_only_complete_accounts(monkeypatch):
    connection = _memory_store(monkeypatch)
    monkeypatch.setattr(paper_methods, "list_accounts", lambda: {"accounts": [
        {"account_id": "equity-a", "strategy_id": "strategy-a", "strategy_version": 1,
         "initial_cash": 100000.0, "cash_balance": 70000.0, "market_value": 35000.0,
         "equity": 105000.0, "realized_pnl": 2000.0, "unrealized_pnl": 3000.0},
        {"account_id": "equity-b", "strategy_id": "strategy-b", "strategy_version": 2,
         "initial_cash": 50000.0, "cash_balance": 50000.0, "market_value": None,
         "equity": None, "realized_pnl": 0.0, "unrealized_pnl": None},
    ]})

    result = paper_reports.record_equity_snapshots()
    assert result["saved_accounts"] == 1
    assert result["skipped_accounts"] == ["equity-b"]
    row = connection.execute(
        "SELECT initial_cash,cash_balance,market_value,equity FROM fusion_paper_equity_snapshot"
    ).fetchone()
    assert tuple(row) == (100000.0, 70000.0, 35000.0, 105000.0)


def test_daily_report_calculates_account_drawdown_from_equity_snapshots(monkeypatch):
    connection = _memory_store(monkeypatch)
    today = datetime.now(timezone.utc).date().isoformat()
    connection.execute("""
        CREATE TABLE fusion_paper_equity_snapshot (
            snapshot_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
            captured_at TEXT NOT NULL, initial_cash REAL NOT NULL,
            cash_balance REAL NOT NULL, market_value REAL NOT NULL,
            equity REAL NOT NULL, realized_pnl REAL NOT NULL,
            unrealized_pnl REAL NOT NULL
        )
    """)
    for index, equity in enumerate((100000.0, 105000.0, 95000.0)):
        connection.execute(
            """INSERT INTO fusion_paper_equity_snapshot
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (f"snapshot-{index}", "account-a", "equity-demo", 1,
             today + f"T07:0{index}:00+00:00", 100000.0,
             equity, 0.0, equity, 0.0, 0.0),
        )
    connection.commit()

    report = paper_reports.generate_daily_report(today)
    assert report["account_equity_return_pct"] == -5.0
    assert report["account_daily_return_pct"] == -5.0
    assert report["account_max_drawdown"] == 10000.0
    assert report["account_max_drawdown_pct"] == 9.5238
    assert report["equity_snapshot_count"] == 3
    assert len(report["equity_curve"]) == 3
    assert report["equity_data_quality"] == "complete"


def test_equity_curve_ignores_incomplete_portfolio_marks(monkeypatch):
    connection = _memory_store(monkeypatch)
    today = datetime.now(timezone.utc).date().isoformat()
    connection.execute("""
        CREATE TABLE fusion_paper_equity_snapshot (
            snapshot_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
            captured_at TEXT NOT NULL, initial_cash REAL NOT NULL,
            cash_balance REAL NOT NULL, market_value REAL NOT NULL,
            equity REAL NOT NULL, realized_pnl REAL NOT NULL,
            unrealized_pnl REAL NOT NULL
        )
    """)
    monkeypatch.setattr(paper_methods, "list_accounts", lambda: {"accounts": [
        {"account_id": "a"}, {"account_id": "b"},
    ]})
    rows = [
        ("a1", "a", 100000.0, 100000.0, today + "T07:00:00+00:00"),
        ("b1", "b", 50000.0, 50000.0, today + "T07:00:00+00:00"),
        ("a2", "a", 100000.0, 110000.0, today + "T07:01:00+00:00"),
    ]
    for snapshot_id, account_id, initial_cash, equity, captured_at in rows:
        connection.execute(
            "INSERT INTO fusion_paper_equity_snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (snapshot_id, account_id, account_id, 1, captured_at, initial_cash,
             equity, 0.0, equity, 0.0, 0.0),
        )
    connection.commit()

    report = paper_reports.generate_daily_report(today)
    assert len(report["equity_curve"]) == 1
    assert report["equity_curve"][0]["equity"] == 150000.0
    assert report["equity_snapshot_coverage"] == 0.5
    assert report["equity_data_quality"] == "partial"
    assert report["account_equity_return_pct"] == 0.0


def test_daily_report_groups_no_trade_and_risk_rejection_reasons(monkeypatch):
    _memory_store(monkeypatch)
    today = datetime.now(timezone.utc).date().isoformat()
    for event_type, code, reason in [
        ("risk_reject", "123001", "单笔风险超过2%"),
        ("risk_reject", "123002", "单笔风险超过2%"),
        ("no_fill", "123003", "成交量口径不可信"),
        ("signal", "123004", "趋势条件未确认"),
    ]:
        fusion_live.record_paper_event({
            "event_type": event_type, "code": code, "strategy_id": "review",
            "strategy_version": 1, "occurred_at": today + "T07:00:00+00:00",
            "market_regime": "bull", "reason": reason,
        })
    for regime, pnl in (("bull", 80.0), ("bear", -30.0)):
        fusion_live.record_paper_event({
            "event_type": "exit", "code": "123010", "strategy_id": "review",
            "strategy_version": 1, "occurred_at": today + "T07:01:00+00:00",
            "market_regime": regime, "pnl": pnl, "reason": "test exit",
        })
    report = paper_reports.generate_daily_report(today)
    assert {item["market_regime"] for item in report["strategy_regime_performance"]} == {"bull", "bear"}
    assert len(report["strategy_regime_performance"]) == 2
    assert report["untraded_reasons"] == [
        {"event_type": "risk_reject", "reason": "单笔风险超过2%", "count": 2},
        {"event_type": "no_fill", "reason": "成交量口径不可信", "count": 1},
    ]
    assert len(report["decision_reasons"]) == 3


def test_daily_report_uses_exchange_local_day_for_utc_events(monkeypatch):
    _memory_store(monkeypatch)
    fusion_live.record_paper_event({
        "event_type": "risk_reject", "code": "123456", "strategy_id": "tz-demo",
        "strategy_version": 1, "occurred_at": "2026-12-02T16:30:00+00:00",
        "market_regime": "bull", "reason": "exchange day boundary",
    })
    report = paper_reports.generate_daily_report("2026-12-03")
    assert report["event_counts"]["risk_reject"] == 1
    assert report["untraded_reasons"][0]["reason"] == "exchange day boundary"


def test_final_daily_report_includes_selected_vs_rejected_review(monkeypatch):
    connection = _memory_store(monkeypatch)
    connection.execute("""
        CREATE TABLE paper_monitor_watchlist_run (
            run_id TEXT PRIMARY KEY, as_of TEXT, rule_version TEXT,
            selected_count INTEGER, created_at TEXT
        )
    """)
    connection.execute(
        "INSERT INTO paper_monitor_watchlist_run VALUES (?,?,?,?,?)",
        ("review-run", "2026-12-02T03:00:00+00:00", "score-v3", 10,
         "2026-12-02T03:00:00+00:00"),
    )
    connection.commit()
    monkeypatch.setattr(paper_watchlist, "review_watchlist_run", lambda run_id, candidate_limit=200: {
        "run_id": run_id, "candidate_count": 30, "reviewed_count": 25,
        "selected_average_240m_pct": 1.2, "rejected_average_240m_pct": -0.3,
        "selected_positive_ratio": 0.7, "rejected_positive_ratio": 0.4,
    })

    report = paper_reports.generate_daily_report("2026-12-02")
    assert report["watchlist_review"]["run_id"] == "review-run"
    assert report["watchlist_review"]["reviewed_count"] == 25


def test_daily_report_requires_positive_capital_base(monkeypatch):
    _memory_store(monkeypatch)
    with __import__("pytest").raises(ValueError, match="资金基数"):
        paper_reports.generate_daily_report(capital_base=0)



def test_daily_report_uses_enabled_strategy_account_capital_for_realized_return(monkeypatch):
    _memory_store(monkeypatch)
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, version: {
        "strategy_id": sid, "version": version, "name": sid,
        "execution": {"paper_quantity": 500, "stop_loss_pct": 0.02},
    })
    fusion_live.approve_live_variant(
        "report-method", 1, "bull", "baseline", "balanced",
        {"oos": True}, True, force=True,
    )
    paper_methods.save_methods([{
        "strategy_id": "report-method", "strategy_version": 1,
        "enabled": True, "initial_cash": 200000,
        "max_position_quantity": 300,
    }])
    today = datetime.now(timezone.utc).date().isoformat()
    fusion_live.record_paper_event({
        "event_type": "exit", "code": "123001", "strategy_id": "report-method",
        "strategy_version": 1, "occurred_at": today + "T07:00:00+00:00",
        "market_regime": "bull", "pnl": 2000, "reason": "close",
    })
    report = paper_reports.generate_daily_report(today)
    assert report["capital_base"] == 200000
    assert report["capital_base_source"] == "active_strategy_accounts"
    assert report["realized_return_pct"] == 1.0
