from datetime import datetime, timezone

import pytest

from backend.domains.trading.account_risk import assess_account, v2_exposure
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository


def test_manual_and_v2_identical_exposure_with_different_cash_conventions():
    balances = dict(frozen_cash=7000, position_value=20000, symbol_value=10000,
                    reservations={"a": 3000, "b": 4000}, symbol="a")
    manual = assess_account(**balances, cash=73000, cash_includes_frozen=False)
    v2 = assess_account(**balances, cash=80000, cash_includes_frozen=True)
    assert manual == v2
    assert manual.available_cash == 73000 and manual.equity == 100000
    assert manual.percentages() == {"single_bond_position_pct": 13, "total_position_pct": 27}
    assert manual.evidence()["symbol_frozen"] == "3000"


@pytest.mark.parametrize("invalid", [
    {"reservations": None}, {"reservations": {"a": -1, "b": 3001}},
    {"frozen_cash": True}, {"position_value": None}, {"symbol_value": 5001},
    {"cash": 100}, {"cash": float("nan")}, {"cash_includes_frozen": 1},
])
def test_missing_or_conflicting_inputs_block(invalid):
    kwargs = dict(cash=5000, cash_includes_frozen=True, frozen_cash=3000, reservations={"a": 3000},
                  position_value=5000, symbol="a", symbol_value=1000)
    with pytest.raises(ValueError):
        assess_account(**{**kwargs, **invalid})


def test_pending_to_partial_and_cancel_releases_exposure_once(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "v2.db"))
    account_id = repo.create_account("risk", 100000)["account_id"]
    order = repo.submit_order(account_id=account_id, symbol="123001", side="BUY",
                              run_id="r", snapshot_id="s", strategy_version="a@1", quantity=30,
                              limit_price=100, fee_rate=0, signal_timestamp=datetime(2026, 1, 5, tzinfo=timezone.utc),
                              idempotency_key="risk-test")
    def exposures():
        account = repo.get_account(account_id)
        value = sum(pos["quantity"] * 100 for pos in account["positions"])
        a = v2_exposure(account, "123001", value, value)
        b = v2_exposure(account, "123002", value, 0)
        assert a["total_position_pct"] == b["total_position_pct"]
        assert b["single_bond_position_pct"] == 0
        return a["single_bond_position_pct"]

    assert exposures() == 3
    repo.record_fill(order_id=order["order_id"], timestamp=datetime(2026, 1, 6, tzinfo=timezone.utc),
                     price=100, quantity=10, fee=0, idempotency_key="partial")
    assert exposures() == 3
    repo.cancel_order(order["order_id"], idempotency_key="release")
    assert exposures() == 1
    assert v2_exposure({"cash": 100, "frozen_cash": 0}, "123001", 0, 0)["total_position_pct"] is None
