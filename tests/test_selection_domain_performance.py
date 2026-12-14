from __future__ import annotations

import pandas as pd

from domains.selection.performance import forward_performance_from_frame


def test_forward_performance_uses_only_completed_days_after_selection_date():
    daily = pd.DataFrame({
        "date": pd.to_datetime([
            "2026-12-14", "2026-12-15", "2026-12-16",
            "2026-12-17", "2026-12-18", "2026-12-21",
        ]),
        "close": [99, 101, 102, 103, 104, 105],
        "high": [100, 102, 103, 104, 105, 106],
        "low": [98, 100, 101, 102, 103, 104],
    })
    result = forward_performance_from_frame(
        daily, 100, "2026-12-14T15:00:00+08:00",
    )
    assert result["state"] == "ready"
    assert result["horizons"]["1d"]["close_return_pct"] == 1.0
    assert result["horizons"]["3d"]["close_return_pct"] == 3.0
    assert result["horizons"]["5d"]["close_return_pct"] == 5.0
    assert result["horizons"]["5d"]["start_date"] == "2026-12-15"
    assert result["horizons"]["5d"]["end_date"] == "2026-12-21"


def test_forward_performance_reports_pending_incomplete_and_invalid_inputs():
    assert forward_performance_from_frame(
        pd.DataFrame(), 100, "2026-12-14",
    ) == {"state": "no_daily_data", "horizons": {}}
    assert forward_performance_from_frame(
        pd.DataFrame({"date": ["2026-12-15"], "close": [101]}),
        100, "2026-12-14",
    )["horizons"]["1d"]["state"] == "incomplete_data"
    assert forward_performance_from_frame(
        pd.DataFrame({"date": ["2026-12-15"], "close": [101],
                      "high": [102], "low": [100]}),
        100, "2026-12-14",
    )["horizons"]["3d"]["state"] == "pending"
    assert forward_performance_from_frame(
        pd.DataFrame(), 0, "2026-12-14",
    )["state"] == "invalid_base_price"
