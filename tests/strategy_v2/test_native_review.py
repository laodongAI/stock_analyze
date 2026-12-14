from __future__ import annotations

import hashlib
import json
import sqlite3

from backend.strategy_v2.application.native_review import (
    NativeReviewUnavailable, V2NativeReviewCalculationService, V2NativeReviewContextBuilder,
)
from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _evidence():
    payload = {
        "evidence_schema_version": 1,
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": "2026-04-01T10:00:00+00:00",
        "as_of": "2026-04-01T10:00:00+00:00",
        "closed_bar": True,
        "market_bar": {
            "schema_version": 1, "timestamp": "2026-04-01T10:00:00+00:00",
            "timeframe": "5m", "complete": True,
            "source_revision": "market-rev-1",
            "ohlcv": {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000},
        },
        "strategy_bindings": {
            kind: {"asset_id": f"{kind}-asset", "version": 2, "content_hash": f"{kind}-hash"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "v2_native_decision": {
            "semantics": "v2_expression_truth", "schema_version": 1,
            "signal": "BLOCKED", "reason_code": "RISK_RULE_BLOCKED",
            "reason": "risk rule unknown",
            "truth": {"selection": "true", "buy": "true", "sell": "unknown", "risk": "unknown"},
            "reasons": {"selection": "selected", "buy": "matched", "sell": "unknown", "risk": "unknown"},
            "position_quantity_before_decision": 0,
        },
        "risk_state": {"estimated_loss_pct": None},
        "order": None, "fills": [],
    }
    digest = hashlib.sha256(_canonical(payload).encode()).hexdigest()
    return [{
        "evidence_id": "evidence-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": payload["bar_timestamp"],
        "payload_hash": digest, "payload": payload,
    }]


def test_native_review_builds_report_without_converting_v2_truth_to_v1_signals(tmp_path):
    evidence = _evidence()
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "timeframe": "5m", "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 1, "open_lots": 1, "closed_quantity": 20, "open_quantity": 20},
        "open_lots": [{
            "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
            "symbol": "123001", "entry_fill_id": "entry-open",
            "remaining_quantity": 20, "holding_minutes_as_of": 15,
        }],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m",
            "code": "123001", "quantity": 20, "pnl": -120.0, "ret": -0.012,
            "entry_at": "2026-04-01T09:55:00+00:00",
            "exit_at": "2026-04-01T10:05:00+00:00",
            "entry_price": 100.0,
            "excursion_bar_count": 1,
            "max_favorable_excursion_pct": 0.02,
            "max_adverse_excursion_pct": 0.01,
            "mfe_at": "2026-04-01T10:00:00Z",
            "mae_at": "2026-04-01T10:00:00+00:00",
            "holding_minutes": 35, "excursion_coverage": "complete_over_run_market_bars",
        }],
    }
    events = [
        {"event_id": "pool-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
         "event_type": "MONITOR_POOL_MEMBERSHIP_OBSERVED",
         "payload": {"symbol": "123001", "bar_timestamp": "2026-04-01T09:55:00+00:00",
                     "membership": "selected", "pool_scope": "single_symbol_backtest"}},
        {"event_id": "pool-2", "run_id": "run-1", "snapshot_id": "snapshot-1",
         "event_type": "MONITOR_POOL_MEMBERSHIP_OBSERVED",
         "payload": {"symbol": "123001", "bar_timestamp": "2026-04-01T10:00:00+00:00",
                     "membership": "excluded", "pool_scope": "single_symbol_backtest"}},
        {"event_id": "blocked-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
         "event_type": "BUY_BLOCKED", "payload": {"symbol": "123001", "reason_code": "RISK_RULE_BLOCKED"}},
        {"event_id": "expired-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
         "event_type": "ORDER_EXPIRED", "side": "SELL", "symbol": "123001",
         "payload": {"order_id": "sell-order", "remaining_quantity": 10}},
    ]
    context = V2NativeReviewContextBuilder().build(
        evidence_records=evidence, trade_reconstruction=trades, events=events,
        run_id="run-1", snapshot_id="snapshot-1",
    )
    report = V2NativeReviewCalculationService().calculate(
        context, report_id="review-1", generated_at="2026-12-14T12:00:00+00:00",
    )
    assert report.source == "automatic"
    assert len(report.metric_definitions) == 3
    assert {item.category for item in report.findings} == {
        "realized_loss", "blocked_buy_decision", "unfilled_sell_order",
        "monitor_pool_transition",
    }
    assert report.strategy_version_refs["buy"]["version"] == 2
    assert "V1 indicator booleans are not derived" in report.metadata_json
    assert '"monitor_pool_transition_count":1' in report.metadata_json
    assert '"mfe_mae_available":true' in report.metadata_json
    assert '"mfe_mae_covered_trade_count":1' in report.metadata_json
    assert '"evidence_id":"evidence-1"' in report.metadata_json
    assert '"indicator_snapshot_hash":' in report.metadata_json
    assert '"trade_id":"trade-1"' in report.metadata_json
    assert '"entry_fill_id":"entry-open"' in report.metadata_json
    assert '"open_lot_count":1' in report.metadata_json
    assert all(item.attributed is False for item in report.findings)


def test_native_review_rejects_tampered_evidence_and_version_drift():
    evidence = _evidence()
    evidence[0]["payload"]["v2_native_decision"]["truth"]["risk"] = "true"
    builder = V2NativeReviewContextBuilder()
    try:
        builder.build(
            evidence_records=evidence,
            trade_reconstruction={"run_id": "run-1", "snapshot_id": "snapshot-1"},
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )
    except ValueError as exc:
        assert "Hash" in str(exc)
    else:
        raise AssertionError("tampered evidence must be rejected")


def test_review_report_repository_is_idempotent_hash_checked_and_append_only(tmp_path):
    evidence = _evidence()
    context = V2NativeReviewContextBuilder().build(
        evidence_records=evidence,
        trade_reconstruction={
            "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
            "market_bars_complete": True, "market_bar_count": 1, "summary": {"closed_trade_lots": 0, "open_lots": 0, "closed_quantity": 0, "open_quantity": 0}, "closed_trade_lots": [],
        },
        events=[], run_id="run-1", snapshot_id="snapshot-1",
    )
    report = V2NativeReviewCalculationService().calculate(
        context, report_id="review-1", generated_at="2026-12-14T12:00:00+00:00",
    )
    path = str(tmp_path / "review.db")
    repository = ReviewReportRepository(path)
    saved = repository.save_report(report)
    again = repository.save_report(report)
    assert saved["report_hash"] == again["report_hash"]
    assert repository.get_report("review-1")["report_hash"] == saved["report_hash"]
    assert repository.get_latest_for_run("run-1")["report_id"] == "review-1"
    with sqlite3.connect(path) as db:
        try:
            db.execute("DELETE FROM strategy_v2_review_reports")
        except sqlite3.IntegrityError as exc:
            assert "immutable" in str(exc)
        else:
            raise AssertionError("review report rows must be immutable")

def test_native_review_rejects_record_payload_identity_mismatch():
    evidence = _evidence()
    evidence[0]["symbol"] = "999999"
    try:
        V2NativeReviewContextBuilder().build(
            evidence_records=evidence,
            trade_reconstruction={"run_id": "run-1", "snapshot_id": "snapshot-1"},
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )
    except NativeReviewUnavailable as exc:
        assert "symbol 不一致" in str(exc)
    else:
        raise AssertionError("record/payload symbol mismatch must be rejected")


def test_native_review_rejects_invalid_ohlcv_marked_complete():
    evidence = _evidence()
    evidence[0]["payload"]["market_bar"]["ohlcv"]["high"] = 98
    evidence[0]["payload_hash"] = hashlib.sha256(
        _canonical(evidence[0]["payload"]).encode()
    ).hexdigest()
    try:
        V2NativeReviewContextBuilder().build(
            evidence_records=evidence,
            trade_reconstruction={"run_id": "run-1", "snapshot_id": "snapshot-1"},
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )
    except NativeReviewUnavailable as exc:
        assert "OHLCV 区间关系无效" in str(exc)
    else:
        raise AssertionError("invalid complete market bar must be rejected")


def test_native_review_rejects_open_lot_without_exact_run_snapshot_binding():
    with __import__("pytest").raises(NativeReviewUnavailable, match="精确的 run/snapshot"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(),
            trade_reconstruction={
                "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
                "market_bars_complete": True, "market_bar_count": 1,
                "closed_trade_lots": [],
                "open_lots": [{"symbol": "123001", "remaining_quantity": 10}],
            },
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_trade_reconstruction_market_coverage_drift():
    with __import__("pytest").raises(NativeReviewUnavailable, match="完整性标记不一致"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(),
            trade_reconstruction={
                "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
                "market_bars_complete": False, "market_bar_count": 0,
                "closed_trade_lots": [], "open_lots": [],
            },
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_closed_trade_with_different_timeframe():
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {}, "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "15m", "quantity": 1, "excursion_coverage": "complete_over_run_market_bars",
            "max_favorable_excursion_pct": 0.01, "max_adverse_excursion_pct": 0.02,
        }],
    }
    with __import__("pytest").raises(NativeReviewUnavailable, match="timeframe"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_non_finite_mfe_mae_values():
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {}, "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "quantity": 1, "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 1,
            "max_favorable_excursion_pct": float("nan"),
            "max_adverse_excursion_pct": 0.02,
        }],
    }
    with __import__("pytest").raises(NativeReviewUnavailable, match="有限数值"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_per_trade_excursion_coverage_claim_drift():
    evidence = _evidence()
    evidence[0]["payload"]["market_bar"]["complete"] = False
    evidence[0]["payload_hash"] = hashlib.sha256(
        _canonical(evidence[0]["payload"]).encode()
    ).hexdigest()
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": False, "market_bar_count": 0,
        "summary": {"closed_trade_lots": 1, "open_lots": 0, "closed_quantity": 1, "open_quantity": 0}, "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "quantity": 1, "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 0,
            "max_favorable_excursion_pct": None, "max_adverse_excursion_pct": None,
        }],
    }
    with __import__("pytest").raises(NativeReviewUnavailable, match="覆盖声明"):
        V2NativeReviewContextBuilder().build(
            evidence_records=evidence, trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_partial_mfe_mae_pair():
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 1, "open_lots": 0, "closed_quantity": 1, "open_quantity": 0},
        "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "quantity": 1,
            "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 1,
            "max_favorable_excursion_pct": 0.01,
            "max_adverse_excursion_pct": None,
        }],
    }
    with __import__("pytest").raises(NativeReviewUnavailable, match="同时存在"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )



def test_native_review_rejects_mfe_timestamp_not_present_in_same_run_market_bars():
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 1, "open_lots": 0, "closed_quantity": 20, "open_quantity": 0},
        "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "code": "123001", "quantity": 20,
            "entry_at": "2026-04-01T09:55:00+00:00",
            "exit_at": "2026-04-01T10:10:00+00:00",
            "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 1,
            "max_favorable_excursion_pct": 0.02,
            "max_adverse_excursion_pct": 0.01,
            "mfe_at": "2026-04-01T10:05:00+00:00",
            "mae_at": "2026-04-01T10:00:00+00:00",
        }],
    }
    with __import__("pytest").raises(NativeReviewUnavailable, match="MFE 时间戳"):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )



def test_native_review_resolves_four_bindings_to_real_immutable_strategy_versions(tmp_path):
    repository = SQLiteStrategyRepository(str(tmp_path / "strategies.sqlite"))
    evidence = _evidence()
    bindings = {}
    for kind in ("selection", "buy", "sell", "risk"):
        version = repository.create_asset(
            name=f"{kind} strategy", strategy_type=kind,
            expression={"node_id": "constant", "value": True},
            validation={}, metadata={"test_asset": True},
        )
        bindings[kind] = {
            "asset_id": version["asset_id"],
            "version": version["version"],
            "content_hash": version["content_hash"],
        }
    evidence[0]["payload"]["strategy_bindings"] = bindings
    evidence[0]["payload_hash"] = hashlib.sha256(
        _canonical(evidence[0]["payload"]).encode()
    ).hexdigest()
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 0, "open_lots": 0, "closed_quantity": 0, "open_quantity": 0},
        "closed_trade_lots": [], "open_lots": [],
    }
    context = V2NativeReviewContextBuilder().build(
        evidence_records=evidence, trade_reconstruction=trades,
        events=[], run_id="run-1", snapshot_id="snapshot-1",
        strategy_repository=repository,
    )
    assert context.strategy_version_refs == bindings

    evidence[0]["payload"]["strategy_bindings"]["buy"]["content_hash"] = "0" * 64
    evidence[0]["payload_hash"] = hashlib.sha256(
        _canonical(evidence[0]["payload"]).encode()
    ).hexdigest()
    with __import__("pytest").raises(NativeReviewUnavailable, match="Hash"):
        V2NativeReviewContextBuilder().build(
            evidence_records=evidence, trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
            strategy_repository=repository,
        )

def test_native_review_reconciles_each_trade_excursion_count_to_exact_entry_exit_bars():
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 1, "open_lots": 0, "closed_quantity": 20, "open_quantity": 0},
        "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "code": "123001", "quantity": 20,
            "entry_at": "2026-04-01T09:55:00+00:00",
            "exit_at": "2026-04-01T10:05:00+00:00",
            "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 0,
            "max_favorable_excursion_pct": None,
            "max_adverse_excursion_pct": None,
        }],
    }
    with __import__("pytest").raises(
        NativeReviewUnavailable, match="entry/exit 区间内真实行情 Bar 数量"
    ):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )



def test_native_review_rejects_mfe_mae_values_not_recomputed_from_real_ohlc():
    import copy
    trades = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "summary": {"closed_trade_lots": 1, "open_lots": 0, "closed_quantity": 20, "open_quantity": 0},
        "open_lots": [],
        "closed_trade_lots": [{
            "trade_id": "trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "timeframe": "5m", "code": "123001", "quantity": 20,
            "entry_at": "2026-04-01T09:55:00+00:00",
            "exit_at": "2026-04-01T10:05:00+00:00",
            "entry_price": 100.0,
            "excursion_coverage": "complete_over_run_market_bars",
            "excursion_bar_count": 1,
            "max_favorable_excursion_pct": 0.025,
            "max_adverse_excursion_pct": 0.01,
            "mfe_at": "2026-04-01T10:00:00Z",
            "mae_at": "2026-04-01T10:00:00+00:00",
        }],
    }
    with __import__("pytest").raises(
        NativeReviewUnavailable, match="MFE/MAE 数值与 entry/exit 区间真实 OHLC 极值重算结果不一致"
    ):
        V2NativeReviewContextBuilder().build(
            evidence_records=_evidence(), trade_reconstruction=trades,
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )


def test_native_review_rejects_non_positive_price_in_complete_market_evidence():
    import copy
    evidence = copy.deepcopy(_evidence())
    evidence[0]["payload"]["market_bar"]["ohlcv"]["low"] = 0
    evidence[0]["payload_hash"] = hashlib.sha256(
        _canonical(evidence[0]["payload"]).encode()
    ).hexdigest()
    with __import__("pytest").raises(
        NativeReviewUnavailable, match="含非正 OHLC 价格"
    ):
        V2NativeReviewContextBuilder().build(
            evidence_records=evidence,
            trade_reconstruction={
                "run_id": "run-1", "snapshot_id": "snapshot-1",
                "timeframe": "5m", "market_bars_complete": True,
                "market_bar_count": 1, "summary": {"closed_trade_lots": 0, "open_lots": 0},
                "closed_trade_lots": [], "open_lots": [],
            },
            events=[], run_id="run-1", snapshot_id="snapshot-1",
        )
