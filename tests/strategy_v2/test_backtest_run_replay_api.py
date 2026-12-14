from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from backend.strategy_v2.api import router


class _RunRepository:
    def __init__(self, evidence):
        self.evidence = evidence

    def get_run(self, run_id):
        return {
            "run_id": run_id, "status": "completed", "report_id": "report-1",
            "snapshot_id": "snapshot-1",
        }

    def list_decision_evidence(self, run_id):
        return self.evidence


class _ReportRepository:
    def __init__(self, report):
        self.report = report

    def get_report(self, report_id):
        return self.report


def _fixture():
    stamps = [
        "2026-04-01T10:00:00+00:00",
        "2026-04-01T10:05:00+00:00",
        "2026-04-01T10:10:00+00:00",
        "2026-04-01T10:15:00+00:00",
    ]
    evidence = []
    for index, stamp in enumerate(stamps):
        ohlcv = {
            "open": 100 + index, "high": 102 + index,
            "low": 99 + index, "close": 101 + index,
            "volume": 1000 + index,
        }
        evidence.append({
            "evidence_id": f"evidence-{index}", "run_id": "run-1",
            "snapshot_id": "snapshot-1", "symbol": "123001",
            "timeframe": "5m", "bar_timestamp": stamp,
            "payload": {
                "run_id": "run-1", "snapshot_id": "snapshot-1",
                "symbol": "123001", "timeframe": "5m",
                "bar_timestamp": stamp, "as_of": stamp, "closed_bar": True,
                "market_bar": {
                    "timestamp": stamp, "timeframe": "5m",
                    "complete": True, "ohlcv": ohlcv,
                },
            },
        })
    report = {
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "market_bar_manifest": {
            "complete": True, "bar_count": 4, "expected_bar_count": 4,
            "sha256": "market-bars-hash",
        },
        "fills": [
            {"fill_id": "buy-1", "symbol": "123001"},
            {"fill_id": "sell-1", "symbol": "123001"},
        ],
        "trade_reconstruction": {
            "timeframe": "5m",
            "closed_trade_lots": [{
                "code": "123001", "entry_at": "2026-04-01T10:05:00+00:00",
                "exit_at": "2026-04-01T10:15:00+00:00",
                "entry_price": 100, "exit_price": 103, "ret": 0.03,
                "mfe_at": "2026-04-01T10:10:00+00:00",
                "mae_at": "2026-04-01T10:10:00+00:00",
                "max_favorable_excursion_pct": 0.04,
                "max_adverse_excursion_pct": 0.01,
            }],
        },
    }
    return evidence, report


def test_v2_run_replay_uses_only_persisted_bars_and_fifo_markers(monkeypatch):
    evidence, report = _fixture()
    monkeypatch.setattr(router, "_backtest_runs", lambda: _RunRepository(evidence))
    monkeypatch.setattr(router, "BacktestReportRepository", lambda _path: _ReportRepository(report))

    result = router.get_strategy_backtest_run_replay_kline(
        "run-1", "123001",
        datetime(2026, 4, 1, 10, 5, tzinfo=timezone.utc),
        datetime(2026, 4, 1, 10, 15, tzinfo=timezone.utc),
    )

    assert result["provenance"]["source"] == "v2_persisted_run_decision_evidence"
    assert result["provenance"]["snapshot_id"] == "snapshot-1"
    assert result["times"] == [
        "2026-04-01T10:00:00+00:00",
        "2026-04-01T10:05:00+00:00",
        "2026-04-01T10:10:00+00:00",
        "2026-04-01T10:15:00+00:00",
    ]
    assert result["provenance"]["warmup_bar_count"] == 1
    assert result["ohlc"][0] == [100.0, 101.0, 99.0, 102.0]
    assert result["fill_count"] == 2
    assert len(result["trades"]) == 1
    assert {mark["kind"] for mark in result["marks"]} == {"mfe_peak", "mae_trough"}
    assert len(result["indicators"]["dif"]) == len(result["times"])


def test_v2_run_replay_fails_closed_when_market_manifest_is_incomplete(monkeypatch):
    evidence, report = _fixture()
    report["market_bar_manifest"]["complete"] = False
    monkeypatch.setattr(router, "_backtest_runs", lambda: _RunRepository(evidence))
    monkeypatch.setattr(router, "BacktestReportRepository", lambda _path: _ReportRepository(report))

    with pytest.raises(HTTPException) as error:
        router.get_strategy_backtest_run_replay_kline(
            "run-1", "123001",
            datetime(2026, 4, 1, 10, 5, tzinfo=timezone.utc),
            datetime(2026, 4, 1, 10, 15, tzinfo=timezone.utc),
        )
    assert error.value.status_code == 409


def test_v2_run_replay_rejects_invalid_code_and_time_range():
    with pytest.raises(HTTPException) as invalid_code:
        router.get_strategy_backtest_run_replay_kline(
            "run-1", "12A001",
            datetime(2026, 4, 1, 10, 5, tzinfo=timezone.utc),
            datetime(2026, 4, 1, 10, 15, tzinfo=timezone.utc),
        )
    assert invalid_code.value.status_code == 422

    with pytest.raises(HTTPException) as invalid_range:
        router.get_strategy_backtest_run_replay_kline(
            "run-1", "123001",
            datetime(2026, 4, 1, 10, 15, tzinfo=timezone.utc),
            datetime(2026, 4, 1, 10, 5, tzinfo=timezone.utc),
        )
    assert invalid_range.value.status_code == 422
