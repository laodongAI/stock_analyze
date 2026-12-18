from datetime import datetime, timedelta, timezone

from backend.strategy_v2.domain.account_state import build_account_state_snapshot


def test_account_snapshot_uses_trusted_marks_and_fails_closed_when_missing():
    as_of = datetime(2026, 12, 18, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    account = {"account_id": "paper-1", "cash": 10000, "frozen_cash": 1000,
               "ledger_event_count": 12,
               "positions": [{"symbol": "123001", "quantity": 10,
                              "frozen_quantity": 2, "average_price": 100}]}
    mark = {"price": 105, "timestamp": as_of.isoformat(), "source": "test",
            "source_revision": "tick-1", "price_basis": "raw"}
    snapshot = build_account_state_snapshot(account, {"123001": mark}, as_of=as_of)
    assert snapshot.available_cash == 9000
    assert snapshot.equity == 11050
    assert snapshot.gross_exposure == 1050
    assert snapshot.unrealized_pnl_gross == 50
    assert snapshot.can_increase_risk is False
    assert snapshot.portfolio_drawdown_pct is None
    assert "portfolio_drawdown_pct" in snapshot.missing_fields


def test_account_snapshot_blocks_new_risk_on_stale_or_missing_mark():
    as_of = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    account = {"account_id": "paper-1", "cash": 10000, "frozen_cash": 0,
               "positions": [{"symbol": "123001", "quantity": 10,
                              "frozen_quantity": 0, "average_price": 100}]}
    stale = {"price": 105, "timestamp": (as_of - timedelta(minutes=10)).isoformat(),
             "source": "test", "source_revision": "old", "price_basis": "raw"}
    snapshot = build_account_state_snapshot(account, {"123001": stale}, as_of=as_of)
    assert snapshot.quality_status == "degraded"
    assert snapshot.equity is None
    assert snapshot.can_increase_risk is False
    assert snapshot.missing_fields == ("positions.123001.trusted_mark",)

def test_account_snapshot_requires_versioned_equity_curve_for_risk_increase():
    as_of = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    account = {"account_id": "paper-1", "cash": 10000, "frozen_cash": 0,
               "positions": [{"symbol": "123001", "quantity": 10,
                              "frozen_quantity": 0, "average_price": 100}]}
    mark = {"price": 105, "timestamp": as_of.isoformat(), "source": "test",
            "source_revision": "tick-1", "price_basis": "raw"}
    snapshot = build_account_state_snapshot(
        account, {"123001": mark}, as_of=as_of,
        portfolio_drawdown_pct=2.5, equity_curve_revision="equity-v1",
    )
    assert snapshot.portfolio_drawdown_pct == 2.5
    assert snapshot.equity_curve_revision == "equity-v1"
    assert snapshot.can_increase_risk is True
    assert snapshot.quality_status == "valid"
