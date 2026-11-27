import pandas as pd
import pytest

from server.helpers import QUAD_MAX_BARS, chart_payload


def _bars(count: int) -> pd.DataFrame:
    dates = pd.date_range("2026-11-02", periods=count, freq="B")
    datetimes = dates + pd.Timedelta(hours=10)
    close = [100.0 + i * 0.1 for i in range(count)]
    return pd.DataFrame({
        "date": dates,
        "datetime": datetimes,
        "open": close,
        "close": close,
        "low": [v - 0.5 for v in close],
        "high": [v + 0.5 for v in close],
        "volume": [1000.0] * count,
    })


@pytest.mark.parametrize("period", ["15", "30", "60", "daily"])
def test_quad_periods_return_only_fifty_bars(period):
    assert QUAD_MAX_BARS[period] == 50
    payload = chart_payload(_bars(80), max_bars=QUAD_MAX_BARS[period])
    assert len(payload["times"]) == 50
    assert len(payload["ohlc"]) == 50
    assert len(payload["volume"]) == 50
    assert len(payload["macd"]["dif"]) == 50


def test_other_quad_periods_keep_existing_limits():
    assert QUAD_MAX_BARS["1"] == 260
    assert QUAD_MAX_BARS["5"] == 900
    assert QUAD_MAX_BARS["weekly"] == 800


def test_chart_payload_exposes_full_year_shanghai_timestamps():
    frame = _bars(2)
    payload = chart_payload(frame, max_bars=2)
    expected = int(pd.Timestamp("2026-11-02 10:00").tz_localize("Asia/Shanghai").timestamp() * 1000)
    assert payload["timestamps"][0] == expected
    assert payload["timestamps"] == sorted(payload["timestamps"])
