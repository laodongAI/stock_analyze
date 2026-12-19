from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from backend.strategy_v2.application.backtest_run_service import BacktestRunService
from backend.strategy_v2.api.router import create_strategy_backtest_review
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.application.serialization import content_hash
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.infrastructure.v1_backtest_context_builder import (
    BuiltBacktestInputs, V1ContextContractError, V1ContextMarketDataError,
    V1ContextRiskStateError,
)
from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.execution_model import ExecutionBar


def _expr(key, op, value):
    return {"type": "operator", "op": op, "args": [
        {"type": "feature", "key": key}, {"type": "literal", "value": value},
    ]}


def _approved_snapshot(path):
    strategies = SQLiteStrategyRepository(path)
    strategies._now = lambda: "2026-02-28T00:00:00+00:00"
    suites = SQLiteSuiteRepository(path)
    suites._now = lambda: "2026-03-01T00:00:00+00:00"
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    expressions = {
        "selection": _expr("bond_rating", "EQ", "AA"),
        "buy": _expr("macd_hist", "GT", 0),
        "sell": _expr("macd_hist", "LT", 0),
        "risk": {"type": "operator", "op": "AND", "args": [
            _expr("is_suspended", "EQ", False),
            _expr("is_redeem_risk", "EQ", False),
            _expr("bond_amount", "GT", 1000000),
            _expr("remaining_years", "GT", 0.5),
        ]},
    }
    bindings = {}
    for kind, expression in expressions.items():
        validation = checker.validate(expression).as_dict()
        metadata = {"validation": validation}
        if kind == "selection":
            metadata["selection_config"] = {"target_count": 10}
        if kind == "risk":
            metadata["risk_policy"] = {
                "max_trade_loss_pct": 2, "stop_loss_pct": 1.5,
                "max_single_bond_position_pct": 20, "max_total_position_pct": 70,
                "max_portfolio_drawdown_pct": 8,
            }
        version = strategies.create_asset(
            name=kind, strategy_type=kind, expression=expression,
            validation=validation, metadata=metadata,
        )
        bindings[kind] = {
            "asset_id": version["asset_id"], "version": 1,
            "content_hash": version["content_hash"],
        }
    suite = suites.create_suite("service suite", bindings)
    loader = lambda report_id: {
        "status": "passed", "suite_hash": suite["content_hash"],
        "out_of_sample": True, "sample_count": 120, "report_hash": "d" * 64,
        "suite_version_created_at": suites.get_version(suite["suite_id"], 1)["created_at"],
        "out_of_sample_start": "2026-04-01T00:00:00+00:00",
        "window_start": "2026-04-01T00:00:00+00:00",
        "window_end": "2026-04-02T00:00:00+00:00", "window_type": "out_of_sample",
        "account_state_evidence_schema_version": 1,
        "metrics": {
            "ledger_balanced": True, "max_drawdown_pct": 1, "max_trade_loss_pct": 1,
            "account_state_snapshot_count": 120, "account_state_snapshot_ready_count": 120,
            "account_state_snapshot_degraded_count": 0,
            "account_equity_curve_snapshot_count": 120,
            "account_equity_curve_ready_count": 120, "account_equity_curve_ready": True,
            "account_equity_curve_revision": "a" * 64,
            "fifo_lots_balanced": True, "fifo_reconciliation": {"balanced": True},
        },
        "execution_model": {"fill_rule": "next_executable_bar_only"},
        "data_provenance": {
            "read_only": True, "point_in_time": True,
            "preflight": {"ready": True, "blockers": []},
        },
    }
    risk_report = RiskReviewService(suites, loader).review(
        suite["suite_id"], 1, backtest_report_id="seed-report")
    approval = suites.approve(suite["suite_id"], 1, risk_report["report_id"], "service-test")
    snapshot = suites.create_snapshot(suite["suite_id"], 1, approval["approval_id"])
    return snapshot


class FakePreflight:
    def __init__(self, ready):
        self.ready = ready
        self.calls = 0

    def inspect(self, **kwargs):
        self.calls += 1
        return {"ready": self.ready, "blockers": [] if self.ready else [
            {"code": "MARKET_TICK_MISSING", "message": "historical execution state missing"}
        ]}


class FakeBuilder:
    def __init__(self, built=None):
        self.built = built
        self.calls = 0
        self.last_kwargs = {}

    def build(self, **kwargs):
        self.calls += 1
        self.last_kwargs = dict(kwargs)
        return self.built(**kwargs) if callable(self.built) else self.built


def _built(snapshot, run_id):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    contexts = []
    future = {}
    for i in range(100):
        stamp = start + timedelta(minutes=5 * i)
        features = {
            "bond_rating": "AA", "macd_hist": 1.0 if i < 50 else -1.0,
            "is_suspended": False, "is_redeem_risk": False,
            "bond_amount": 2_000_000, "remaining_years": 2.0, "bond_price": 100.0,
            "__market_bar__": {
                "timestamp": stamp.isoformat(), "timeframe": "5m", "is_closed": True,
                "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000,
                "volume_source": "test", "volume_unit": "张", "volume_mode": "per_bar",
                "volume_period": "5", "volume_trusted": True, "source_revision": "rev-1",
                "source": "test", "price_basis": "raw", "indicator_implementation": "v2-indicators-1",
            },
            "__meta__": {
                "closed_bar": True, "fresh": True, "validity": "valid",
                "warmup_complete": True, "source": "test", "source_revision": "rev-1",
                "price_basis": "raw", "timeframe": "5m",
                "bar_timestamp": stamp.isoformat(), "as_of": stamp.isoformat(),
                "feature_validity": {
                    "bond_rating": True, "macd_hist": True, "is_suspended": True,
                    "is_redeem_risk": True, "bond_amount": True, "remaining_years": True,
                },
                "feature_fresh": {
                    "bond_rating": True, "macd_hist": True, "is_suspended": True,
                    "is_redeem_risk": True, "bond_amount": True, "remaining_years": True,
                },
                "feature_warmup_complete": {
                    "bond_rating": True, "macd_hist": True, "is_suspended": True,
                    "is_redeem_risk": True, "bond_amount": True, "remaining_years": True,
                },
            },
        }
        contexts.append(DecisionContext(
            run_id=run_id, snapshot_id=snapshot["snapshot_id"], symbol="123001",
            timeframe="5m", as_of=stamp, bar_timestamp=stamp, closed_bar=True,
            features=features, risk_state={}, execution_mode="backtest",
        ))
        if i < 99:
            next_stamp = stamp + timedelta(minutes=5)
            future[stamp] = (ExecutionBar(
                next_stamp, 100, 101, 99, 100, 1000,
                volume_trusted=True, status_trusted=True, limits_trusted=True,
                limit_up=120, limit_down=80, bar_open_timestamp=stamp,
            ),)
    return BuiltBacktestInputs(
        tuple(contexts), future,
        {"source": "test-v1", "read_only": True, "point_in_time": True},
    )


def test_service_runs_server_built_contexts_and_persists_full_evidence(tmp_path):
    path = str(tmp_path / "strategy-v2.db")
    snapshot = _approved_snapshot(path)
    preflight = FakePreflight(True)
    builder = FakeBuilder(_built(snapshot, "service-run-1"))
    service = BacktestRunService(
        path, str(tmp_path / "store.db"), preflight=preflight, context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="service-run-1", snapshot_id=snapshot["snapshot_id"], code="123001",
        timeframe="5m", start=start, end=start + timedelta(minutes=5 * 99),
        account_name="service-account", starting_cash=100000,
        window_type="out_of_sample", out_of_sample_start=start,
        participation_rate=1, slippage_bps=0, fee_rate=0, index_code="399001",
    )
    assert preflight.calls == 1 and builder.calls == 1
    assert builder.last_kwargs["index_code"] == "399001"
    assert result["run"]["request"]["index_code"] == "399001"
    assert result["run"]["status"] == "completed"
    assert result["run"]["snapshot_id"] == snapshot["snapshot_id"]
    assert result["report"]["suite_hash"] == snapshot["suite_hash"]
    assert result["provenance"]["point_in_time"] is True
    assert result["report"]["data_provenance"]["source"] == "test-v1"
    assert result["report"]["metrics"]["ledger_balanced"] is True
    assert result["report"]["metrics"]["fill_count"] >= 2
    assert result["report"]["equity_curve"][0]["timestamp"] == (
        start + timedelta(minutes=5)
    ).isoformat()


def test_service_persists_preflight_block_and_never_builds_context(tmp_path):
    path = str(tmp_path / "strategy-v2.db")
    snapshot = _approved_snapshot(path)
    preflight = FakePreflight(False)
    builder = FakeBuilder()
    service = BacktestRunService(
        path, str(tmp_path / "store.db"), preflight=preflight, context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="blocked-run-1", snapshot_id=snapshot["snapshot_id"], code="123001",
        timeframe="5m", start=start, end=start + timedelta(minutes=5),
        account_name="blocked-account", starting_cash=100000,
    )
    assert result["status"] == "blocked"
    assert result["run"]["status"] == "blocked"
    assert builder.calls == 0
    assert BacktestRunRepository(path).list_events("blocked-run-1")[-1]["event_type"] == "RUN_BLOCKED"


def test_service_creates_research_snapshot_for_unapproved_suite(tmp_path):
    path = str(tmp_path / "research-suite.db")
    approved = _approved_snapshot(path)
    preflight = FakePreflight(False)
    builder = FakeBuilder()
    service = BacktestRunService(
        path, str(tmp_path / "store.db"), preflight=preflight, context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="research-run-1", suite_id=approved["suite_id"], suite_version=1,
        code="123001", timeframe="5m", start=start, end=start + timedelta(minutes=5),
        account_name="research-account", starting_cash=100000,
    )
    assert result["status"] == "blocked"
    research = service.suites.get_snapshot(result["run"]["snapshot_id"])
    assert research["snapshot_type"] == "research"
    assert research["approval_id"] is None
    assert builder.calls == 0


def test_research_backtest_report_can_feed_suite_risk_review(tmp_path):
    path = str(tmp_path / "research-evidence.db")
    suite_snapshot = _approved_snapshot(path)
    preflight = FakePreflight(True)
    builder = FakeBuilder(lambda **kwargs: _built(
        {"snapshot_id": kwargs["snapshot_id"]}, kwargs["run_id"],
    ))
    service = BacktestRunService(
        path, str(tmp_path / "store.db"), preflight=preflight, context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="research-evidence-run", suite_id=suite_snapshot["suite_id"],
        suite_version=1, code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=5 * 99), account_name="research-evidence",
        starting_cash=100000, window_type="out_of_sample",
        out_of_sample_start=start, participation_rate=1, slippage_bps=0, fee_rate=0,
    )
    assert result["status"] == "passed"
    assert result["run"]["snapshot_id"] == result["report"]["snapshot_id"]
    reviewed = RiskReviewService(service.suites, service.reports.get_report).review(
        suite_snapshot["suite_id"], 1, backtest_report_id=result["report"]["report_id"],
    )
    assert reviewed["status"] == "passed"


def test_service_rejects_user_declared_oos_before_suite_freeze(tmp_path):
    path = str(tmp_path / "premature-oos.db")
    snapshot = _approved_snapshot(path)
    preflight = FakePreflight(True)
    builder = FakeBuilder()
    service = BacktestRunService(
        path, str(tmp_path / "store.db"), preflight=preflight, context_builder=builder,
    )
    start = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="晚于不可变套装版本冻结时间"):
        service.run(
            run_id="premature-oos-run", snapshot_id=snapshot["snapshot_id"],
            code="123001", timeframe="5m", start=start,
            end=start + timedelta(minutes=5), account_name="premature-oos",
            starting_cash=100000, window_type="out_of_sample",
            out_of_sample_start=start,
        )
    assert preflight.calls == 0
    assert builder.calls == 0

def test_service_persists_preflight_database_error_as_environment_failure(tmp_path):
    path = str(tmp_path / "strategy-v2.db")
    snapshot = _approved_snapshot(path)

    class BrokenPreflight:
        def inspect(self, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    builder = FakeBuilder()
    service = BacktestRunService(
        path, str(tmp_path / "store.db"),
        preflight=BrokenPreflight(), context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="preflight-db-error-run", snapshot_id=snapshot["snapshot_id"],
        code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=5), account_name="preflight-error",
        starting_cash=100000,
    )
    assert result["status"] == "failed"
    assert result["run"]["status"] == "failed"
    assert result["run"]["error_code"] == "V1_PREFLIGHT_DATABASE_ERROR"
    assert result["preflight"]["blockers"][0]["code"] == "V1_PREFLIGHT_DATABASE_ERROR"
    assert "database is locked" not in result["run"].get("error_message", "")
    assert builder.calls == 0
    assert BacktestRunRepository(path).list_events("preflight-db-error-run")[-1]["event_type"] == "RUN_FAILED"

@pytest.mark.parametrize(("error", "expected_code", "must_not_persist"), [
    (sqlite3.OperationalError("database is locked"),
     "V1_CONTEXT_DATABASE_ERROR", "database is locked"),
    (OSError(r"C:\\private\\store.db is unavailable"),
     "V1_CONTEXT_ENVIRONMENT_ERROR", "private"),
    (V1ContextMarketDataError("指定时间窗口没有已完成的债券 Bar"),
     "V1_CONTEXT_MARKET_DATA_ERROR", None),
    (V1ContextContractError("特征 as_of 与当前 Bar 时间不一致"),
     "V1_CONTEXT_CONTRACT_ERROR", None),
    (V1ContextRiskStateError("历史风险状态解析失败"),
     "V1_CONTEXT_RISK_STATE_ERROR", None),
    (RuntimeError("internal diagnostic secret"),
     "V1_CONTEXT_UNEXPECTED_ERROR", "internal diagnostic secret"),
])
def test_service_persists_actionable_context_build_failure_categories(
    tmp_path, error, expected_code, must_not_persist,
):
    path = str(tmp_path / "context-failure.db")
    snapshot = _approved_snapshot(path)

    class BrokenBuilder:
        calls = 0

        def build(self, **kwargs):
            self.calls += 1
            raise error

    builder = BrokenBuilder()
    service = BacktestRunService(
        path, str(tmp_path / "store.db"),
        preflight=FakePreflight(True), context_builder=builder,
    )
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    result = service.run(
        run_id="context-failure-" + expected_code.lower(),
        snapshot_id=snapshot["snapshot_id"], code="123001", timeframe="5m",
        start=start, end=start + timedelta(minutes=5),
        account_name="context-failure", starting_cash=100000,
    )

    assert result["status"] == "failed"
    assert result["run"]["status"] == "failed"
    assert result["run"]["error_code"] == expected_code
    assert result["run"]["result"]["reason"] == expected_code
    assert result["run"]["result"]["diagnostic_error_type"] == type(error).__name__
    assert result["run"]["result"]["diagnostic_phase"] == "V1BacktestContextBuilder.build"
    diagnostic = result["run"]["result"]
    assert diagnostic["diagnostic_error_type"] == type(error).__name__
    assert diagnostic["diagnostic_id"]
    assert diagnostic["diagnostic_source"].count(":") >= 2
    assert diagnostic["diagnostic_stack"]
    assert diagnostic["diagnostic_stack_sha256"]
    assert diagnostic["diagnostic_stack"][-1]["function"] == "build"
    assert builder.calls == 1
    if expected_code == "V1_CONTEXT_UNEXPECTED_ERROR":
        assert "internal diagnostic secret" not in str(diagnostic)
    if must_not_persist:
        assert must_not_persist not in result["run"].get("error_message", "")


def test_completed_runtime_report_passes_native_review_end_to_end(tmp_path, monkeypatch):
    path = str(tmp_path / "strategy-v2-native-review.sqlite")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", path)
    snapshot = _approved_snapshot(path)
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    builder = FakeBuilder(_built(snapshot, "native-review-e2e"))
    service = BacktestRunService(
        path, str(tmp_path / "store.db"),
        preflight=FakePreflight(True), context_builder=builder,
    )
    result = service.run(
        run_id="native-review-e2e", snapshot_id=snapshot["snapshot_id"],
        code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=5 * 99), account_name="native-review-account",
        starting_cash=100000, window_type="out_of_sample",
        out_of_sample_start=start, participation_rate=1, slippage_bps=0, fee_rate=0,
    )
    assert result["run"]["status"] == "completed"
    report = result["report"]
    assert report["run_id"] == "native-review-e2e"
    assert report["snapshot_id"] == snapshot["snapshot_id"]
    assert report["metrics"]["fill_count"] >= 2
    # Invoke the same production review handler used by the API, not a fake
    # report fixture or a hand-built FIFO object.
    reviewed = create_strategy_backtest_review("native-review-e2e")
    assert reviewed["ok"] is True
    assert reviewed["review"]["run_id"] == "native-review-e2e"
    assert reviewed["review"]["snapshot_id"] == snapshot["snapshot_id"]
    metadata = json.loads(reviewed["review"]["metadata_json"])
    expected = [{"evidence_id": entry["evidence_id"], "payload_hash": entry["payload_hash"]}
                for entry in report["decision_evidence_manifest"]]
    assert len(expected) == 100
    assert metadata["evidence_manifest_hash"] == content_hash(expected)


def test_service_persists_empty_server_context_as_failed_run(tmp_path):
    path = str(tmp_path / "strategy-v2-empty-context.db")
    snapshot = _approved_snapshot(path)
    start = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    builder = FakeBuilder(BuiltBacktestInputs((), {}, {"source": "test-v1"}))
    service = BacktestRunService(
        path, str(tmp_path / "store.db"),
        preflight=FakePreflight(True), context_builder=builder,
    )

    result = service.run(
        run_id="empty-context-run", snapshot_id=snapshot["snapshot_id"],
        code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=30), account_name="empty-context",
        starting_cash=100000, window_type="out_of_sample",
        out_of_sample_start=start, participation_rate=1,
        slippage_bps=0, fee_rate=0,
    )

    assert result["status"] == "failed"
    assert result["run"]["status"] == "failed"
    assert result["run"]["error_code"] == "V1_CONTEXT_CONTRACT_ERROR"
    assert result["run"]["result"]["reason"] == "V1_CONTEXT_CONTRACT_ERROR"
