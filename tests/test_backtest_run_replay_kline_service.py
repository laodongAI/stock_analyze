from datetime import datetime, timezone

import pytest

from backend.strategy_v2.application.backtest_run_replay_kline import (
    BacktestRunReplayKlineService, ReplayKlineError,
)


STAMP = "2026-11-16T10:00:00+00:00"


class _Runs:
    def get_run(self, run_id):
        return {
            "run_id": run_id, "status": "completed", "report_id": "r1",
            "snapshot_id": "s1",
        }

    def list_decision_evidence(self, run_id):
        return [{
            "run_id": run_id, "snapshot_id": "s1", "symbol": "123456",
            "timeframe": "5m", "bar_timestamp": STAMP,
            "payload": {
                "run_id": run_id, "snapshot_id": "s1", "symbol": "123456",
                "timeframe": "5m", "closed_bar": True, "as_of": STAMP,
                "bar_timestamp": STAMP,
                "market_bar": {
                    "complete": True, "timestamp": STAMP, "timeframe": "5m",
                    "ohlcv": {"open": 100, "high": 103, "low": 99, "close": 102, "volume": 1000},
                },
            },
        }]


class _Reports:
    def get_report(self, report_id):
        return {
            "run_id": "run-1", "snapshot_id": "s1",
            "market_bar_manifest": {
                "complete": True, "expected_bar_count": 1, "bar_count": 1,
                "sha256": "manifest-hash",
            },
            "trade_reconstruction": {"timeframe": "5m", "closed_trade_lots": []},
            "fills": [],
        }


def _service(reports=None):
    return BacktestRunReplayKlineService(
        run_repository=_Runs(), report_repository=reports or _Reports(),
        replay_indicators=lambda highs, lows, closes: {"count": len(closes)},
    )


def test_replay_kline_uses_only_persisted_run_evidence():
    result = _service().query(
        "run-1", "123456",
        datetime(2026, 11, 16, 9, 55, tzinfo=timezone.utc),
        datetime(2026, 11, 16, 10, 5, tzinfo=timezone.utc),
    )
    assert result["times"] == [STAMP]
    assert result["ohlc"] == [[100.0, 102.0, 99.0, 103.0]]
    assert result["provenance"]["source"] == "v2_persisted_run_decision_evidence"
    assert result["provenance"]["market_bar_manifest_hash"] == "manifest-hash"


def test_replay_kline_rejects_manifest_evidence_count_mismatch():
    class _BadReports(_Reports):
        def get_report(self, report_id):
            result = super().get_report(report_id)
            result["market_bar_manifest"]["expected_bar_count"] = 2
            return result

    with pytest.raises(ReplayKlineError) as error:
        _service(_BadReports()).query(
            "run-1", "123456",
            datetime(2026, 11, 16, 9, 55, tzinfo=timezone.utc),
            datetime(2026, 11, 16, 10, 5, tzinfo=timezone.utc),
        )
    assert error.value.status_code == 409
