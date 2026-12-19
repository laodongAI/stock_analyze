from __future__ import annotations

from datetime import datetime
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.api import router
from backend.strategy_v2.application.external_broker_ingestion import ExternalBrokerEvidenceIngestionService
from backend.strategy_v2.application.external_reconciliation import ExternalBrokerRunReconciliationService
from backend.strategy_v2.application.eastmoney_deal_adapter import normalize_eastmoney_deals
from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips
from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import V1EastMoneyDealReader
from types import SimpleNamespace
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



def _bind_ingestion(monkeypatch, evidence, *, run_repository=None,
                    paper_repository=None, reader=None):
    service = ExternalBrokerEvidenceIngestionService(
        run_repository=run_repository or _RunRepository({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "account_id": "paper-1", "status": "completed",
        }),
        paper_account_repository=paper_repository or SimpleNamespace(get_order=lambda _id: {}),
        report_repository=SimpleNamespace(get_report=lambda _id: None),
        evidence_repository=evidence,
        deal_reader=reader or SimpleNamespace(load_deals=lambda **_kwargs: {
            "rows": [], "source": "test", "database": "test.db",
            "row_count": 0, "missing_deal_id_count": 0,
        }),
        normalize_deals=normalize_eastmoney_deals,
    )
    monkeypatch.setattr(
        router, "external_broker_evidence_ingestion_service", lambda: service,
    )
    return service


def _bind_reconciliation(monkeypatch, evidence, run_repository, paper_repository):
    service = ExternalBrokerRunReconciliationService(
        run_repository=run_repository,
        evidence_repository=evidence,
        paper_account_repository=paper_repository,
        rebuild_round_trips=rebuild_round_trips,
    )
    monkeypatch.setattr(
        router, "external_broker_run_reconciliation_service", lambda: service,
    )
    return service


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
    _bind_ingestion(
        monkeypatch, evidence, run_repository=_RunRepository(run),
        paper_repository=Paper(),
    )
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
        symbol="123255", side="SELL", quantity=10, limit_price=121.5, fee_rate=0,
        idempotency_key="sell-order", signal_timestamp=t2, strategy_version="sell-v1",
    )
    from backend.strategy_v2.application.errors import AccountError
    with pytest.raises(AccountError, match="卖出成交价低于订单价格下限"):
        paper.record_fill(order_id=sell["order_id"], timestamp=t3, quantity=10,
                          price=121.49, fee=0.13, idempotency_key="invalid-sell-fill")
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
    _bind_reconciliation(
        monkeypatch, evidence,
        _RunRepository({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "account_id": account["account_id"], "status": "completed",
        }),
        paper,
    )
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
          "order_no": "O-001", "fee": None}],
        account_id="broker-1", timezone_name="Asia/Shanghai", order_mapping={"O-001": {
            "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
            "strategy_version": "buy-v3", "v2_account_id": "paper-1",
            "v2_order_id": "paper-order-1",
        }},
    )
    evidence.persist_candidates(
        source="eastmoney", external_account_id="broker-1",
        candidates=normalized["candidates"],
    )
    _bind_reconciliation(
        monkeypatch, evidence,
        _RunRepository({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "account_id": "paper-1", "status": "completed",
        }),
        SQLitePaperAccountRepository(database),
    )
    result = router.get_external_broker_run_reconciliation(
        "run-1", external_account_id="broker-1",
    )
    assert result["status"] == "blocked"
    assert result["blocked_count"] == 1
    assert "MISSING_VERIFIED_FEE" in result["blockers"][0]["blockers"]


def test_ocr_sync_endpoint_reads_v1_deal_table_and_persists_mapped_fill(monkeypatch, tmp_path):
    v1_database = str(tmp_path / "v1-store.db")
    with sqlite3.connect(v1_database) as db:
        db.execute("""
            CREATE TABLE em_deal(
                id INTEGER PRIMARY KEY, trade_date TEXT, ts TEXT, code TEXT, name TEXT,
                side TEXT, price REAL, num INTEGER, amount REAL, deal_no TEXT,
                order_no TEXT, market TEXT, shareholder TEXT, raw TEXT
            )
        """)
        db.execute(
            """INSERT INTO em_deal
               (trade_date,ts,code,name,side,price,num,amount,deal_no,order_no,market,shareholder,raw)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("2026-12-14", "09:31:00", "123255", "CB", "买入", 118.25, 10,
             1182.5, "D-001", "EM-O-1", "SH", "A", '{"fee":0.12}'),
        )
    evidence = ExternalBrokerEvidenceRepository(str(tmp_path / "external-sync.db"))
    evidence.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-1",
        "external_order_id": "EM-O-1", "v2_account_id": "paper-1",
        "v2_order_id": "paper-order-1", "run_id": "run-1",
        "snapshot_id": "snapshot-1", "timeframe": "5m",
        "strategy_version": "buy-v1",
    })
    monkeypatch.setenv("V1_MARKET_DB_PATH", v1_database)
    _bind_ingestion(
        monkeypatch, evidence, reader=V1EastMoneyDealReader(v1_database),
    )
    result = router.sync_external_broker_deals_from_ocr({
        "external_account_id": "broker-1", "timezone": "Asia/Shanghai", "limit": 100,
    })
    assert result["ocr_rows"] == 1
    assert result["normalization"]["accounting_eligible_count"] == 1
    assert result["persistence"] == {"inserted": 1, "replayed": 0}
    stored = evidence.list_fills(run_id="run-1", source="eastmoney")
    assert stored[0]["external_deal_id"] == "D-001"
    assert stored[0]["v2_order_id"] == "paper-order-1"
