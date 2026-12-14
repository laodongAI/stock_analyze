from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.api import router
from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
    ExternalBrokerEvidenceRepository,
)
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository


TZ = ZoneInfo("Asia/Shanghai")


class _RunRepository:
    def __init__(self, run):
        self.run = run

    def get_run(self, run_id):
        assert run_id == self.run["run_id"]
        return dict(self.run)


def _stamp(day, hour, minute):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def test_create_external_order_mapping_checks_exact_v2_order_ownership(monkeypatch, tmp_path):
    evidence = ExternalBrokerEvidenceRepository(str(tmp_path / "mapping-api.db"))
    run = {"run_id": "run-1", "snapshot_id": "snapshot-1",
           "account_id": "paper-1", "status": "completed"}
    class Paper:
        def get_order(self, order_id):
            return {"order_id": order_id, "account_id": "paper-1", "run_id": "run-1",
                    "snapshot_id": "snapshot-1", "strategy_version": "buy-v1"}
    monkeypatch.setattr(router, "_backtest_runs", lambda: _RunRepository(run))
    monkeypatch.setattr(router, "_paper_accounts", lambda: Paper())
    monkeypatch.setattr(router, "_external_broker_evidence", lambda: evidence)
    result = router.create_external_broker_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-1",
        "external_order_id": "broker-order-1", "v2_account_id": "paper-1",
        "v2_order_id": "paper-order-1", "run_id": "run-1",
        "timeframe": "5m", "strategy_version": "buy-v1",
    })
    assert result["mapping"]["v2_order_id"] == "paper-order-1"
    with pytest.raises(Exception):
        router.create_external_broker_order_mapping({
            "source": "eastmoney", "external_account_id": "broker-1",
            "external_order_id": "broker-order-1", "v2_account_id": "paper-1",
            "v2_order_id": "other-order", "run_id": "run-1",
            "timeframe": "5m", "strategy_version": "buy-v1",
        })


def test_external_reconciliation_reports_same_run_fill_and_fifo_variances(monkeypatch, tmp_path):
    database = str(tmp_path / "broker-reconciliation.db")
    paper = SQLitePaperAccountRepository(database)
    evidence = ExternalBrokerEvidenceRepository(database)
    account = paper.create_account("paper-run", 10000)
    t0, t1, t2, t3 = _stamp(14, 9, 30), _stamp(14, 9, 31), _stamp(14, 9, 35), _stamp(14, 9, 36)
    buy = paper.submit_order(
        account_id=account["account_id"], run_id="run-1", snapshot_id="snapshot-1",
        symbol="123255", side="BUY", quantity=10, limit_price=120, fee_rate=0,
        idempotency_key="buy-order", signal_timestamp=t0, strategy_version="buy-v1",
    )
    paper.record_fill(order_id=buy["order_id"], timestamp=t1, quantity=10,
                      price=118.25, fee=0.12, idempotency_key="buy-fill")
    sell = paper.submit_order(
        account_id=account["account_id"], run_id="run-1", snapshot_id="snapshot-1",
        symbol="123255", side="SELL", quantity=10, limit_price=125, fee_rate=0,
        idempotency_key="sell-order", signal_timestamp=t2, strategy_version="sell-v1",
    )
    paper.record_fill(order_id=sell["order_id"], timestamp=t3, quantity=10,
                      price=121.5, fee=0.13, idempotency_key="sell-fill")

    for external_order, v2_order, strategy_version in [
        ("EM-BUY-1", buy, "buy-v1"), ("EM-SELL-1", sell, "sell-v1")
    ]:
        evidence.create_order_mapping({
            "source": "eastmoney", "external_account_id": "broker-1",
            "external_order_id": external_order, "v2_account_id": account["account_id"],
            "v2_order_id": v2_order["order_id"], "run_id": "run-1",
            "snapshot_id": "snapshot-1", "timeframe": "5m",
            "strategy_version": strategy_version,
        })
    rows = [
        {"trade_date": "2026-12-14", "ts": "09:31:00", "code": "123255",
         "side": "买入", "price": 118.25, "num": 10, "fee": 0.12,
         "deal_no": "D-BUY-1", "order_no": "EM-BUY-1"},
        {"trade_date": "2026-12-14", "ts": "09:36:00", "code": "123255",
         "side": "卖出", "price": 121.5, "num": 10, "fee": 0.13,
         "deal_no": "D-SELL-1", "order_no": "EM-SELL-1"},
    ]
    from backend.strategy_v2.application.eastmoney_deal_adapter import normalize_eastmoney_deals
    mapping_rows = evidence.list_order_mappings(source="eastmoney", external_account_id="broker-1")
    mapping = {item["external_order_id"]: {
        key: item[key] for key in (
            "run_id", "snapshot_id", "timeframe", "strategy_version",
            "v2_account_id", "v2_order_id",
        )
    } for item in mapping_rows}
    normalized = normalize_eastmoney_deals(
        rows, account_id="broker-1", timezone_name="Asia/Shanghai", order_mapping=mapping,
    )
    evidence.persist_candidates(
        source="eastmoney", external_account_id="broker-1",
        candidates=normalized["candidates"],
    )
    monkeypatch.setattr(router, "_backtest_runs", lambda: _RunRepository({
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "account_id": account["account_id"], "status": "completed",
    }))
    monkeypatch.setattr(router, "_paper_accounts", lambda: paper)
    monkeypatch.setattr(router, "_external_broker_evidence", lambda: evidence)
    result = router.get_external_broker_run_reconciliation(
        "run-1", external_account_id="broker-1",
    )
    assert result["status"] == "matched"
    assert result["external_fill_count"] == 2
    assert result["paper_fill_count"] == 2
    assert result["difference_count"] == 0
    assert result["external_fifo"]["summary"]["closed_quantity"] == 10


def test_external_reconciliation_fails_closed_for_blocked_evidence(monkeypatch, tmp_path):
    database = str(tmp_path / "broker-blocked.db")
    evidence = ExternalBrokerEvidenceRepository(database)
    from backend.strategy_v2.application.eastmoney_deal_adapter import normalize_eastmoney_deals
    normalized = normalize_eastmoney_deals(
        [{"trade_date": "2026-12-14", "ts": "09:31:00", "code": "123255",
          "side": "买入", "price": 118.25, "num": 10, "deal_no": "D-1",
          "order_no": "unmapped"}],
        account_id="broker-1", timezone_name="Asia/Shanghai", order_mapping={},
    )
    evidence.persist_candidates(
        source="eastmoney", external_account_id="broker-1",
        candidates=normalized["candidates"],
    )
    monkeypatch.setattr(router, "_backtest_runs", lambda: _RunRepository({
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "account_id": "paper-1", "status": "completed",
    }))
    monkeypatch.setattr(router, "_external_broker_evidence", lambda: evidence)
    result = router.get_external_broker_run_reconciliation(
        "run-1", external_account_id="broker-1",
    )
    assert result["status"] == "blocked"
    assert result["blocked_count"] == 1
    assert "UNMAPPED_V2_ORDER" in result["blockers"][0]["blockers"]
