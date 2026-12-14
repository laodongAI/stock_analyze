from __future__ import annotations

import pandas as pd

from domains.market import bar_aggregation


def test_minute_aggregation_preserves_bar_end_boundaries_and_ohlcv_semantics():
    frame = pd.DataFrame({
        "datetime": pd.to_datetime([
            "2026-12-14 09:35", "2026-12-14 09:40", "2026-12-14 09:45",
            "2026-12-14 13:05", "2026-12-14 13:10",
        ]),
        "open": [10, 11, 12, 13, 14],
        "high": [11, 12, 13, 14, 15],
        "low": [9, 10, 11, 12, 13],
        "close": [10.5, 11.5, 12.5, 13.5, 14.5],
        "volume": [100, 200, 300, 400, 500],
    })

    result = bar_aggregation.resample_minute_from5(frame, 15)

    assert result["datetime"].tolist() == [
        pd.Timestamp("2026-12-14 09:45"),
        pd.Timestamp("2026-12-14 13:15"),
    ]
    assert result.iloc[0][["open", "high", "low", "close", "volume"]].tolist() == [
        10, 13, 9, 12.5, 600,
    ]
    assert result.iloc[1]["volume"] == 900


def test_weekly_aggregation_labels_week_by_last_trading_day():
    frame = pd.DataFrame({
        "date": pd.to_datetime(["2026-12-07", "2026-12-08", "2026-12-14"]),
        "open": [10, 11, 12], "high": [12, 13, 14], "low": [9, 10, 11],
        "close": [11, 12, 13], "volume": [100, 200, 300],
    })

    result = bar_aggregation.resample_weekly(frame)

    assert result["date"].tolist() == [
        pd.Timestamp("2026-12-08"), pd.Timestamp("2026-12-14")
    ]
    assert result.iloc[0]["volume"] == 300
    assert result.iloc[1]["volume"] == 300
