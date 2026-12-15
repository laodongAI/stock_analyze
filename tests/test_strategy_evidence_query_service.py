import pytest

from backend.strategy_v2.application.evidence_query_service import (
    EvidenceQueryError, StrategyEvidenceQueryService,
)


class Runs:
    def __init__(self, run=None):
        self.run = run or {"snapshot_id": "snap-1", "account_id": "acct-1"}

    def get_run(self, run_id):
        return self.run


class Reviews:
    def __init__(self, latest=None, report=None):
        self.latest, self.report = latest, report

    def get_latest_for_run(self, run_id):
        return self.latest

    def get_report(self, report_id):
        return self.report


class Parity:
    def list_reports(self, **kwargs):
        return [{"run_id": kwargs["run_id"]}]

    def get_report(self, report_id):
        return {"report_id": report_id}

    def assess(self, report_id, **kwargs):
        return {"report_id": report_id, **kwargs}


class Reports:
    def get_report(self, report_id):
        return {"report_id": report_id}


class Accounts:
    def list_account_orders(self, account_id, *, run_id):
        return [{"account_id": account_id, "run_id": run_id}]


class Broker:
    def list_order_mappings(self, **kwargs):
        return [kwargs]

    def list_account_fills(self, **kwargs):
        return [kwargs]


class Pools:
    def list_snapshots(self, pool_id, limit):
        return [{"pool_id": pool_id, "limit": limit}]

    def get_snapshot(self, snapshot_id):
        return {"snapshot_id": snapshot_id}


def service(*, run=None, latest=None):
    return StrategyEvidenceQueryService(
        runs=Runs(run), reviews=Reviews(latest=latest, report={"id": "review"}),
        parity=Parity(), reports=Reports(), paper_accounts=Accounts(),
        broker_evidence=Broker(), monitor_pools=Pools(),
    )


def test_latest_review_requires_matching_immutable_snapshot():
    query = service(latest={"snapshot_id": "snap-1"})
    assert query.latest_review_for_run("run-1")["snapshot_id"] == "snap-1"

    mismatched = service(latest={"snapshot_id": "other"})
    with pytest.raises(EvidenceQueryError, match="快照绑定不一致"):
        mismatched.latest_review_for_run("run-1")


def test_latest_review_missing_is_not_silently_treated_as_empty():
    with pytest.raises(EvidenceQueryError, match="尚未生成"):
        service().latest_review_for_run("run-1")


def test_paper_orders_are_scoped_to_exact_run_and_account():
    result = service().paper_orders("run-1")
    assert result == {
        "run_id": "run-1", "snapshot_id": "snap-1", "account_id": "acct-1",
        "orders": [{"account_id": "acct-1", "run_id": "run-1"}],
    }

    with pytest.raises(EvidenceQueryError, match="没有关联"):
        service(run={"snapshot_id": "snap-1"}).paper_orders("run-1")


def test_report_and_external_evidence_queries_keep_source_scope():
    query = service()
    assert query.review_report("r") == {"id": "review"}
    assert query.parity_report("p") == {"report_id": "p"}
    assert query.external_order_mappings(external_account_id="broker", run_id="run") == [{
        "source": "eastmoney", "external_account_id": "broker", "run_id": "run",
    }]
    assert query.external_deals(external_account_id="broker", run_id=None) == [{
        "source": "eastmoney", "external_account_id": "broker", "run_id": None,
    }]


def test_missing_report_and_monitor_snapshot_are_explicit_errors():
    query = service()
    query.reviews.report = None
    with pytest.raises(EvidenceQueryError, match="复盘报告不存在"):
        query.review_report("missing")
    query.monitor_pools.get_snapshot = lambda _: None
    with pytest.raises(EvidenceQueryError, match="监控池快照不存在"):
        query.monitor_snapshot("missing")
