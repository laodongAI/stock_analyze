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


def test_external_reconciliation_uses_real_v2_fill_ids_and_exact_broker_deal_lineage(tmp_path):
    from datetime import datetime, timedelta, timezone

    from backend.strategy_v2.application.external_reconciliation import (
        ExternalBrokerRunReconciliationService,
    )
    from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips
    from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
        ExternalBrokerEvidenceRepository,
    )
    from backend.strategy_v2.infrastructure.paper_account_repository import (
        SQLitePaperAccountRepository,
    )

    run_id, snapshot_id, broker_account = "run-real-1", "snapshot-real-1", "broker-real-1"
    strategy_version = "strategy-v7"
    paper = SQLitePaperAccountRepository(str(tmp_path / "paper-v2.sqlite"))
    evidence = ExternalBrokerEvidenceRepository(str(tmp_path / "broker-evidence.sqlite"))
    account = paper.create_account("real-reconciliation", 100_000)
    start = datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc)

    buy_order = paper.submit_order(
        account_id=account["account_id"], run_id=run_id, snapshot_id=snapshot_id,
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0.01, idempotency_key="buy-idem", signal_timestamp=start,
        strategy_version=strategy_version,
    )
    buy_fill_at = start + timedelta(minutes=5)
    buy_fill = paper.record_fill(
        order_id=buy_order["order_id"], timestamp=buy_fill_at, quantity=10,
        price=100, fee=1, idempotency_key="buy-fill-idem",
    )
    sell_order = paper.submit_order(
        account_id=account["account_id"], run_id=run_id, snapshot_id=snapshot_id,
        symbol="123001", side="SELL", quantity=10, limit_price=110,
        fee_rate=0.01, idempotency_key="sell-idem",
        signal_timestamp=start + timedelta(minutes=6),
        strategy_version=strategy_version,
    )
    sell_fill_at = start + timedelta(minutes=10)
    sell_fill = paper.record_fill(
        order_id=sell_order["order_id"], timestamp=sell_fill_at, quantity=10,
        price=110, fee=1, idempotency_key="sell-fill-idem",
    )

    mappings = [
        ("broker-order-buy", buy_order),
        ("broker-order-sell", sell_order),
    ]
    for external_order_id, order in mappings:
        evidence.create_order_mapping({
            "source": "eastmoney", "external_account_id": broker_account,
            "external_order_id": external_order_id,
            "v2_account_id": account["account_id"], "v2_order_id": order["order_id"],
            "run_id": run_id, "snapshot_id": snapshot_id, "timeframe": "5m",
            "strategy_version": strategy_version,
        })

    candidates = []
    for deal_id, external_order_id, order, fill in (
        ("broker-deal-buy", "broker-order-buy", buy_order, buy_fill),
        ("broker-deal-sell", "broker-order-sell", sell_order, sell_fill),
    ):
        candidates.append({
            "external_deal_id": deal_id, "trade_date": "2026-12-15",
            "external_order_id": external_order_id, "symbol": "123001",
            "side": order["side"], "timestamp": fill["timestamp"],
            "quantity": fill["quantity"], "price": fill["price"], "fee": fill["fee"],
            "gross_amount": fill["quantity"] * fill["price"],
            "fill_id": f"external-fill-{deal_id}", "accounting_eligible": True,
            "blockers": [], "v2_account_id": account["account_id"],
            "v2_order_id": order["order_id"], "run_id": run_id,
            "snapshot_id": snapshot_id, "timeframe": "5m",
            "strategy_version": strategy_version,
        })
    assert evidence.persist_candidates(
        source="eastmoney", external_account_id=broker_account,
        candidates=candidates,
    ) == {"inserted": 2, "replayed": 0}

    class _Runs:
        def get_run(self, requested_run_id):
            assert requested_run_id == run_id
            return {
                "status": "completed", "account_id": account["account_id"],
                "snapshot_id": snapshot_id,
            }

    service = ExternalBrokerRunReconciliationService(
        run_repository=_Runs(), evidence_repository=evidence,
        paper_account_repository=paper, rebuild_round_trips=rebuild_round_trips,
    )
    result = service.reconcile(run_id, broker_account)

    assert result["status"] == "matched"
    assert result["difference_count"] == 0
    assert result["fill_lineage_matched"] == 2
    by_deal = {item["external_deal_id"]: item for item in result["fill_lineage"]}
    assert by_deal["broker-deal-buy"]["v2_fill_id"] == buy_fill["fill_id"]
    assert by_deal["broker-deal-buy"]["v2_order_id"] == buy_order["order_id"]
    assert by_deal["broker-deal-sell"]["v2_fill_id"] == sell_fill["fill_id"]
    assert by_deal["broker-deal-sell"]["v2_order_id"] == sell_order["order_id"]
    assert result["external_fifo"]["summary"]["closed_quantity"] == 10
    assert result["paper_fifo"]["summary"]["closed_quantity"] == 10
    broker_lot = result["external_fifo"]["closed_trade_lots"][0]
    paper_lot = result["paper_fifo"]["closed_trade_lots"][0]
    assert broker_lot["entry_external_deal_id"] == "broker-deal-buy"
    assert broker_lot["exit_external_deal_id"] == "broker-deal-sell"
    assert broker_lot["entry_v2_order_id"] == buy_order["order_id"]
    assert broker_lot["exit_v2_order_id"] == sell_order["order_id"]
    assert paper_lot["entry_v2_fill_id"] == buy_fill["fill_id"]
    assert paper_lot["exit_v2_fill_id"] == sell_fill["fill_id"]
    assert paper.reconcile_account(account["account_id"])["balanced"] is True


def test_external_reconciliation_reports_unmatched_broker_deal_to_v2_fill_lineage():
    paper, external, order = _rows()
    mismatched = {**external, "price": 100.25}
    result = _service([mismatched], [paper], [order]).reconcile("run-1", "broker-1")

    assert result["status"] == "variance"
    assert result["fill_lineage_matched"] == 0
    assert result["fill_lineage"][0]["status"] == "unmatched"
    assert result["fill_lineage"][0]["external_deal_id"] is None
    assert result["fill_lineage"][0]["v2_fill_id"] is None
    assert any(item["scope"] == "fill_lineage" for item in result["differences"])
