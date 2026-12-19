from __future__ import annotations

from types import SimpleNamespace
import hashlib
import json

from backend.strategy_v2.application import review_parity_service as service_module
from backend.strategy_v2.application.review_parity_service import (
    ReviewParityUnavailable, _frame_from_evidence,
    _compare_v1_v2_trade_execution,
)
from backend.strategy_v2.infrastructure.review_parity_repository import ReviewParityRepository


def _evidence():
    payload = {
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": "2026-04-01T10:00:00+08:00",
        "as_of": "2026-04-01T10:00:00+08:00", "closed_bar": True,
        "feature_snapshot": {
            "__meta__": {"fresh": True, "validity": "valid"},
            "idx_regime15": "red", "j15l": 20.0, "k15l": 30.0,
            "d15l": 35.0, "vr5": 1.5, "stk_ret3": 0.01,
            "stk_day_ret": 0.02, "stk_hist15": 0.01,
            "c15_breakout_high": 100.0, "c15_low_prev": 98.0,
            "phase": "AT", "f15_bars": 1, "hist": 0.2,
            "hist_prev5": 0.1, "prev_low5": 99.0, "node_mod": 600,
        },
        "strategy_bindings": {
            kind: {"asset_id": f"{kind}-asset", "version": 2, "content_hash": f"{kind}-hash"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "market_bar": {
            "complete": True, "timestamp": "2026-04-01T10:00:00+08:00",
            "timeframe": "5m", "source_revision": "market-r1",
            "ohlcv": {
                "open": 100.0, "high": 102.0, "low": 99.0,
                "close": 101.0, "volume": 1000.0,
            },
        },
    }
    digest = hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return [{
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": payload["bar_timestamp"], "payload_hash": digest,
        "payload": payload,
    }]


def _rehash(record):
    record["payload_hash"] = hashlib.sha256(json.dumps(
        record["payload"], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _v2_trade_reconstruction():
    return {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "market_bars_complete": True, "market_bar_count": 1,
        "closed_trade_lots": [{
            "trade_id": "v2-trade-1", "run_id": "run-1", "snapshot_id": "snapshot-1",
            "code": "123001", "quantity": 10, "pnl": 12.5,
            "entry_at": "2026-04-01T09:35:00+08:00",
            "exit_at": "2026-04-01T09:40:00+08:00",
            "entry_fill_id": "external-fill-buy", "exit_fill_id": "external-fill-sell",
            "entry_external_source": "eastmoney", "exit_external_source": "eastmoney",
            "entry_external_order_id": "broker-buy", "exit_external_order_id": "broker-sell",
            "entry_external_deal_id": "deal-buy", "exit_external_deal_id": "deal-sell",
            "entry_v2_order_id": "paper-buy", "exit_v2_order_id": "paper-sell",
            "entry_v2_account_id": "paper-account", "exit_v2_account_id": "paper-account",
            "entry_strategy_version": "suite-1@v1", "exit_strategy_version": "suite-1@v1",
        }],
        "open_lots": [],
        "summary": {"closed_quantity": 10, "open_quantity": 0},
        "external_broker_evidence": {
            "source": "eastmoney", "external_account_id": "broker-account",
            "strategy_version": "suite-1@v1", "fill_count": 2,
            "mapped_v2_order_count": 2, "v2_order_ids": ["paper-buy", "paper-sell"],
            "paper_ledger_mutated": False,
        },
    }


def test_parity_service_replays_pinned_v1_on_persisted_v2_market_frames(
    tmp_path, monkeypatch,
):
    import stock_analysis.strategy_set_engine as engine_v1
    import stock_analysis.strategy_set_store as set_store

    calls = {}
    frozen = SimpleNamespace(
        rules=SimpleNamespace(digest=lambda: "frozen-v1-rules-hash"),
    )
    monkeypatch.setattr(set_store, "load_strategy_set", lambda strategy_id, version: frozen)

    def replay(data, sets, **kwargs):
        calls["data"] = data
        calls["sets"] = sets
        calls["kwargs"] = kwargs
        kwargs["sink"]("event", {"strategy_id": "legacy-v1", "event_type": "BUY_BLOCKED"})
        return {"sets": [{"trades": [{
            "trade_id": "v1-trade", "code": "123001",
            "entry_at": "2026-04-01T09:35:00+08:00",
            "exit_at": "2026-04-01T09:40:00+08:00",
            "quantity": 10, "pnl": 12.5,
        }], "open_positions": 0}]}

    monkeypatch.setattr(engine_v1, "replay", replay)

    class FakeParityRunner:
        def run(self, *, legacy_data, strategy_set, trades, events):
            calls["runner"] = {
                "legacy_data": legacy_data, "strategy_set": strategy_set,
                "trades": trades, "events": events,
            }
            return {
                "status": "parity", "same_input": True,
                "input_fingerprint": {
                    "market_snapshot_hash": "market",
                    "strategy_parameters_hash": "params",
                    "trade_input_hash": "trades",
                    "event_input_hash": "events",
                },
                "metrics": {
                    key: {"equal": True, "difference_count": 0,
                          "differences": [], "differences_truncated": False}
                    for key in ("losses", "missed_buys", "missed_sells")
                },
                "summary": {"equal_metrics": 3, "total_metrics": 3, "difference_count": 0},
                "execution": {"native_v2_truth_used_as_legacy_signal": False},
            }

    monkeypatch.setattr(service_module, "ReviewParityRunner", FakeParityRunner)
    repository = ReviewParityRepository(str(tmp_path / "parity.db"))
    result = service_module.ReviewParityService().run_for_backtest(
        run={"run_id": "run-1", "snapshot_id": "snapshot-1", "status": "completed",
             "request": {"timeframe": "5m", "context_count": 1}},
        evidence_records=_evidence(),
        v2_trade_reconstruction=_v2_trade_reconstruction(),
        v1_strategy_id="legacy-v1", v1_strategy_version=3,
        repository=repository,
    )
    assert result["report"]["same_input"] is True
    assert result["report"]["execution"]["source_run_id"] == "run-1"
    assert result["report"]["execution"]["v1_baseline"]["version"] == 3
    native = result["report"]["execution"]["v2_native_trade_reconstruction"]
    assert native["run_id"] == "run-1"
    assert native["snapshot_id"] == "snapshot-1"
    assert native["closed_trade_count"] == 1
    assert native["net_realized_pnl"] == 12.5
    assert native["market_bars_complete"] is True
    lineage = result["report"]["execution"]["external_broker_fifo_review_lineage"]
    assert lineage["external_fill_count"] == 2
    assert lineage["paper_ledger_mutated"] is False
    assert lineage["lots"][0]["entry_external_order_id"] == "broker-buy"
    assert lineage["lots"][0]["exit_external_order_id"] == "broker-sell"
    assert lineage["lots"][0]["entry_v2_order_id"] == "paper-buy"
    assert lineage["lots"][0]["exit_v2_order_id"] == "paper-sell"
    assert calls["kwargs"]["versions"] == {"legacy-v1": 3}
    frame = calls["data"]["123001"].frame
    assert str(frame["dt"].iloc[0]) == "2026-04-01 10:00:00"
    assert frame.iloc[0]["close"] == 101.0
    assert calls["runner"]["trades"][0]["trade_id"] == "v1-trade"
    trade_parity = result["report"]["execution"]["trade_execution_parity"]
    assert trade_parity["status"] == "parity"
    assert trade_parity["matched_v1_trade_count"] == 1
    assert trade_parity["unmatched_v2_trade_count"] == 0
    assert calls["runner"]["events"][0]["event_type"] == "BUY_BLOCKED"


def test_parity_service_rejects_uncompleted_run_or_non_five_minute_evidence(tmp_path):
    repository = ReviewParityRepository(str(tmp_path / "parity.db"))
    service = service_module.ReviewParityService()
    with __import__("pytest").raises(service_module.ReviewParityUnavailable):
        service.run_for_backtest(
            run={"run_id": "run-1", "snapshot_id": "snapshot-1", "status": "running"},
            evidence_records=_evidence(), v1_strategy_id="legacy-v1",
            v1_strategy_version=1, repository=repository,
        )
    with __import__("pytest").raises(
        service_module.ReviewParityUnavailable, match="原生交易回合没有绑定"
    ):
        service.run_for_backtest(
            run={"run_id": "run-1", "snapshot_id": "snapshot-1", "status": "completed",
                 "request": {"timeframe": "5m"}},
            evidence_records=_evidence(), v1_strategy_id="legacy-v1",
            v1_strategy_version=1, repository=repository,
        )
    evidence = _evidence()
    evidence[0]["timeframe"] = "15m"
    evidence[0]["payload"]["timeframe"] = "15m"
    evidence[0]["payload"]["market_bar"]["timeframe"] = "15m"
    _rehash(evidence[0])
    with __import__("pytest").raises(service_module.ReviewParityUnavailable, match="5m"):
        service_module._frame_from_evidence(evidence)

def test_parity_frame_rejects_duplicate_timestamps_instead_of_silently_deduplicating():
    evidence = _evidence()
    duplicate = {
        **evidence[0],
        "payload": {
            **evidence[0]["payload"],
            "market_bar": {
                **evidence[0]["payload"]["market_bar"],
                "ohlcv": {
                    **evidence[0]["payload"]["market_bar"]["ohlcv"],
                    "close": 99.0,
                },
            },
        },
    }
    _rehash(duplicate)
    with __import__("pytest").raises(ReviewParityUnavailable, match="重复 Bar 时间戳"):
        _frame_from_evidence([evidence[0], duplicate])


def test_parity_frame_rejects_record_payload_identity_mismatch():
    evidence = _evidence()
    evidence[0]["payload"]["symbol"] = "999999"
    _rehash(evidence[0])
    with __import__("pytest").raises(ReviewParityUnavailable, match="symbol 不一致"):
        _frame_from_evidence(evidence)


def test_parity_frame_rejects_non_finite_or_invalid_ohlcv():
    evidence = _evidence()
    evidence[0]["payload"]["market_bar"]["ohlcv"]["high"] = float("nan")
    with __import__("pytest").raises(ReviewParityUnavailable, match="payload_hash"):
        _frame_from_evidence(evidence)


def test_parity_service_rejects_v2_trade_reconstruction_from_another_snapshot(tmp_path):
    reconstruction = _v2_trade_reconstruction()
    reconstruction["snapshot_id"] = "other-snapshot"
    repository = ReviewParityRepository(str(tmp_path / "parity-mismatch.db"))
    with __import__("pytest").raises(ReviewParityUnavailable, match="run/snapshot/5m"):
        service_module.ReviewParityService().run_for_backtest(
            run={"run_id": "run-1", "snapshot_id": "snapshot-1", "status": "completed",
                 "request": {"timeframe": "5m", "context_count": 1}},
            evidence_records=_evidence(), v2_trade_reconstruction=reconstruction,
            v1_strategy_id="legacy-v1", v1_strategy_version=1, repository=repository,
        )



def test_review_parity_rejects_broker_fifo_lot_with_missing_v2_order_link():
    reconstruction = _v2_trade_reconstruction()
    reconstruction["closed_trade_lots"][0]["exit_v2_order_id"] = "unmapped-paper-order"
    with __import__("pytest").raises(ReviewParityUnavailable, match="出场批次"):
        service_module._external_broker_review_lineage(
            reconstruction, run_id="run-1", snapshot_id="snapshot-1",
            closed_trades=reconstruction["closed_trade_lots"],
            open_lots=reconstruction["open_lots"],
        )



def test_trade_execution_parity_reports_quantity_and_pnl_differences():
    v1 = [{
        "trade_id": "v1-1", "code": "123001",
        "entry_at": "2026-04-01T09:35:00+08:00",
        "exit_at": "2026-04-01T09:40:00+08:00",
        "quantity": 10, "pnl": 12.5,
    }]
    v2 = [{
        "trade_id": "v2-1", "code": "123001",
        "entry_at": "2026-04-01T09:35:00+08:00",
        "exit_at": "2026-04-01T09:40:00+08:00",
        "quantity": 8, "pnl": 10.0,
        "entry_fill_id": "buy-1", "exit_fill_id": "sell-1",
    }]
    report = _compare_v1_v2_trade_execution(v1, v2, [])
    assert report["status"] == "diverged"
    assert report["differences"][0]["quantity_diff"] == -2
    assert report["differences"][0]["pnl_diff"] == -2.5


def test_trade_execution_parity_does_not_claim_open_position_equivalence():
    v1 = [{
        "trade_id": "v1-1", "code": "123001",
        "entry_at": "2026-04-01T09:35:00+08:00",
        "exit_at": "2026-04-01T09:40:00+08:00",
        "quantity": 10, "pnl": 12.5,
    }]
    v2 = [{
        "trade_id": "v2-1", "code": "123001",
        "entry_at": "2026-04-01T09:35:00+08:00",
        "exit_at": "2026-04-01T09:40:00+08:00",
        "quantity": 10, "pnl": 12.5,
    }]
    report = _compare_v1_v2_trade_execution(
        v1, v2, [{"symbol": "123001", "remaining_quantity": 1}],
    )
    assert report["closed_trade_status"] == "parity"
    assert report["open_position_status"] == "not_proven"
    assert report["status"] == "not_proven"



def test_review_parity_rejects_broker_fifo_reconstruction_from_another_snapshot():
    reconstruction = _v2_trade_reconstruction()
    reconstruction["snapshot_id"] = "different-snapshot"
    with __import__("pytest").raises(ReviewParityUnavailable, match="run_id/snapshot_id"):
        service_module._external_broker_review_lineage(
            reconstruction, run_id="run-1", snapshot_id="snapshot-1",
            closed_trades=reconstruction["closed_trade_lots"],
            open_lots=reconstruction["open_lots"],
        )
