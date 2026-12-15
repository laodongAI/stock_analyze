from types import SimpleNamespace

import pytest

from backend.strategy_v2.application.external_broker_ingestion import (
    ExternalBrokerEvidenceIngestionService, ExternalBrokerIngestionError,
)


class _Runs:
    def get_run(self, run_id):
        return {
            "status": "completed", "account_id": "acct-v2",
            "snapshot_id": "snapshot-1", "report_id": "report-1",
        }


class _Accounts:
    def get_order(self, order_id):
        return {
            "account_id": "acct-v2", "run_id": "run-1",
            "snapshot_id": "snapshot-1", "strategy_version": "v3",
        }


class _Reports:
    def get_report(self, report_id):
        return {"trade_reconstruction": {"timeframe": "5m"}}


class _Evidence:
    def __init__(self):
        self.mapping = None
        self.candidates = None

    def create_order_mapping(self, payload):
        self.mapping = payload
        return {"mapping_id": "mapping-1", **payload}

    def list_order_mappings(self, **kwargs):
        return [{
            "external_order_id": "broker-order-1", "run_id": "run-1",
            "snapshot_id": "snapshot-1", "timeframe": "5m",
            "strategy_version": "v3", "v2_account_id": "acct-v2",
            "v2_order_id": "order-1",
        }]

    def persist_candidates(self, **kwargs):
        self.candidates = kwargs["candidates"]
        return {"inserted": len(self.candidates)}


class _Reader:
    def load_deals(self, limit):
        return {
            "rows": [{"deal_id": "deal-1"}], "source": "em_deal",
            "database": "store.db", "row_count": 1, "missing_deal_id_count": 0,
        }


def _service():
    evidence = _Evidence()
    normalized = {
        "source": "eastmoney", "account_id": "broker-acct", "timezone": "Asia/Shanghai",
        "candidate_count": 1, "accounting_eligible_count": 1,
        "blocked_count": 0, "limitations": [],
        "candidates": [{"deal_id": "deal-1", "accounting_eligible": True}],
    }
    service = ExternalBrokerEvidenceIngestionService(
        run_repository=_Runs(), paper_account_repository=_Accounts(),
        report_repository=_Reports(), evidence_repository=evidence,
        deal_reader=_Reader(), normalize_deals=lambda *args, **kwargs: normalized,
    )
    return service, evidence


def test_external_order_mapping_checks_run_account_order_snapshot_version_and_timeframe():
    service, evidence = _service()
    result = service.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-acct",
        "external_order_id": "broker-order-1", "v2_order_id": "order-1",
        "run_id": "run-1", "timeframe": "5m", "strategy_version": "v3",
    })
    assert result["mapping_id"] == "mapping-1"
    assert evidence.mapping["snapshot_id"] == "snapshot-1"
    assert evidence.mapping["v2_account_id"] == "acct-v2"


def test_external_order_mapping_rejects_timeframe_or_strategy_version_mismatch():
    service, _ = _service()
    with pytest.raises(ExternalBrokerIngestionError, match="策略版本"):
        service.create_order_mapping({
            "external_account_id": "broker-acct", "external_order_id": "broker-order-1",
            "v2_order_id": "order-1", "run_id": "run-1",
            "timeframe": "5m", "strategy_version": "v2",
        })


def test_external_deal_ingest_and_ocr_sync_share_normalization_and_persistence():
    service, evidence = _service()
    direct = service.ingest_deals({
        "external_account_id": "broker-acct", "rows": [{"deal_id": "deal-1"}],
    })
    synced = service.sync_from_ocr({"external_account_id": "broker-acct", "limit": 100})
    assert direct["normalization"]["accounting_eligible_count"] == 1
    assert synced["source"] == "em_deal"
    assert synced["ocr_rows"] == 1
    assert evidence.candidates == [{"deal_id": "deal-1", "accounting_eligible": True}]


def test_external_deal_ingest_requires_account_and_rows():
    service, _ = _service()
    with pytest.raises(ExternalBrokerIngestionError, match="rows 列表必填"):
        service.ingest_deals({"external_account_id": "broker-acct", "rows": None})
