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
    lot = {"lot_id":"lot-1","source_fill_id":"fill-1","symbol":"123001",
           "opened_at":(as_of-timedelta(hours=1)).isoformat(),"execution_sequence":1,
           "original_quantity":10,"remaining_quantity":10,"unit_cost":101.0}
    snapshot = build_account_state_snapshot(account, {"123001": mark}, as_of=as_of, fifo_lots=[lot])
    assert snapshot.available_cash == 9000
    assert snapshot.equity == 11050
    assert snapshot.gross_exposure == 1050
    assert snapshot.unrealized_pnl_gross == 50
    assert snapshot.unrealized_pnl_fifo_after_entry_fee_before_exit_fee == 40
    assert snapshot.fifo_lot_count == 1
    assert snapshot.positions[0].fifo_lots[0].holding_calendar_days == 1 / 24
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
    assert "positions.123001.trusted_mark" in snapshot.missing_fields

def test_account_snapshot_requires_versioned_equity_curve_for_risk_increase():
    as_of = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    account = {"account_id": "paper-1", "cash": 10000, "frozen_cash": 0,
               "positions": [{"symbol": "123001", "quantity": 10,
                              "frozen_quantity": 0, "average_price": 100}]}
    mark = {"price": 105, "timestamp": as_of.isoformat(), "source": "test",
            "source_revision": "tick-1", "price_basis": "raw"}
    lot = {"lot_id":"lot-1","source_fill_id":"fill-1","symbol":"123001",
           "opened_at":(as_of-timedelta(days=1)).isoformat(),"execution_sequence":1,
           "original_quantity":10,"remaining_quantity":10,"unit_cost":100.0}
    snapshot = build_account_state_snapshot(
        account, {"123001": mark}, as_of=as_of, portfolio_drawdown_pct=2.5,
        equity_curve_revision="equity-v1", fifo_lots=[lot],
    )
    assert snapshot.portfolio_drawdown_pct == 2.5
    assert snapshot.equity_curve_revision == "equity-v1"
    assert snapshot.can_increase_risk is True
    assert snapshot.quality_status == "valid"



def test_account_snapshot_blocks_new_risk_when_fifo_lots_do_not_reconcile():
    as_of = datetime(2026,12,18,10,0,tzinfo=timezone.utc)
    account = {"account_id":"paper-1","cash":10000,"frozen_cash":0,
               "positions":[{"symbol":"123001","quantity":10,"frozen_quantity":0,"average_price":100}]}
    mark = {"price":105,"timestamp":as_of.isoformat(),"source":"test","source_revision":"tick-1","price_basis":"raw"}
    lot = {"lot_id":"lot-1","source_fill_id":"fill-1","symbol":"123001",
           "opened_at":(as_of-timedelta(hours=1)).isoformat(),"execution_sequence":1,
           "original_quantity":10,"remaining_quantity":9,"unit_cost":100.0}
    snapshot = build_account_state_snapshot(
        account,{"123001":mark},as_of=as_of,portfolio_drawdown_pct=1.0,
        equity_curve_revision="equity-v1",fifo_lots=[lot],
    )
    assert snapshot.unrealized_pnl_fifo_after_entry_fee_before_exit_fee is None
    assert snapshot.fifo_lot_reconciliation_status == "not_reconciled"
    assert snapshot.can_increase_risk is False


def test_closed_fifo_history_without_position_requires_valid_zero_balance():
    as_of = datetime(2026, 12, 18, 10, tzinfo=timezone.utc)
    account = {"account_id": "paper-1", "cash": 10000, "frozen_cash": 0, "positions": []}
    lot = {"lot_id": "l1", "source_fill_id": "f1", "symbol": "123001",
           "opened_at": as_of.isoformat(), "execution_sequence": 1,
           "original_quantity": 10, "remaining_quantity": 0, "unit_cost": 100}

    def snapshot(**changes):
        return build_account_state_snapshot(
            account, {}, as_of=as_of, portfolio_drawdown_pct=0, equity_curve_revision="v1",
            fifo_lots=[{**lot, **changes}],
        )

    assert snapshot().can_increase_risk
    assert snapshot().fifo_lot_count == 0
    assert not snapshot(remaining_quantity=1).can_increase_risk
    assert not snapshot(remaining_quantity=False).can_increase_risk
    assert not snapshot(source_fill_id="").can_increase_risk
    assert not snapshot(opened_at=(as_of + timedelta(minutes=1)).isoformat()).can_increase_risk
