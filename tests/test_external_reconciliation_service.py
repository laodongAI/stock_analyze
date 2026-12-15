import pytest

from backend.strategy_v2.application.external_reconciliation import (
    ExternalBrokerRunReconciliationService,
    ExternalReconciliationError,
)


class _Runs:
    def get_run(self, run_id):
        return {
            "status": "completed", "account_id": "acct-1", "snapshot_id": "snap-1",
        }


class _Evidence:
    def __init__(self, rows):
        self.rows = rows

    def list_fills(self, *, run_id, source):
        assert source == "eastmoney"
        return self.rows


class _Accounts:
    def __init__(self, fills, orders):
        self.fills, self.orders = fills, orders

    def list_account_fills(self, account_id, *, run_id):
        return [dict(item) for item in self.fills]

    def list_account_orders(self, account_id, *, run_id):
        return self.orders


def _rows():
    paper_fill = {
        "fill_id": "fill-1", "order_id": "v2-order-1", "symbol": "123001",
        "side": "buy", "timestamp": "2026-12-15T09:35:00+08:00",
        "quantity": 10, "price": 100.0, "fee": 0.5,
    }
    external_fill = {
        **paper_fill, "external_account_id": "broker-1",
        "v2_account_id": "acct-1", "v2_order_id": "v2-order-1",
        "snapshot_id": "snap-1", "accounting_eligible": True,
        "payload": {"timeframe": "5m"},
    }
    paper_order = {
        "order_id": "v2-order-1", "snapshot_id": "snap-1",
        "symbol": "123001", "side": "buy",
    }
    return paper_fill, external_fill, paper_order


def _service(external, paper, orders):
    return ExternalBrokerRunReconciliationService(
        run_repository=_Runs(), evidence_repository=_Evidence(external),
        paper_account_repository=_Accounts(paper, orders),
        rebuild_round_trips=lambda *args, **kwargs: {"closed_trade_lots": []},
    )


def test_external_reconciliation_matches_exact_order_and_fill_groups():
    paper, external, order = _rows()
    result = _service([external], [paper], [order]).reconcile("run-1", "broker-1")
    assert result["status"] == "matched"
    assert result["difference_count"] == 0
    assert result["external_fill_count"] == 1
    assert result["limitations"][1].startswith("按精确 V2 委托映射")


def test_external_reconciliation_refuses_ambiguous_same_second_fills():
    paper, external, order = _rows()
    duplicate = {**external, "fill_id": "fill-2"}
    with pytest.raises(ExternalReconciliationError) as error:
        _service([external, duplicate], [paper], [order]).reconcile("run-1", "broker-1")
    assert error.value.status_code == 409
    assert "拒绝猜测 FIFO" in str(error.value)


def test_external_reconciliation_blocks_ineligible_broker_evidence():
    _, external, _ = _rows()
    blocked = {**external, "accounting_eligible": False, "blockers": ["fee_missing"]}
    result = _service([blocked], [], []).reconcile("run-1", "broker-1")
    assert result["status"] == "blocked"
    assert result["blockers"][0]["blockers"] == ["fee_missing"]
