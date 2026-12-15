from types import SimpleNamespace

import pandas as pd

from application.services.strategy_set_kline_review import StrategySetKlineReviewService


class _Market:
    def __init__(self, bars):
        self.bars = bars

    def minute_bars(self, asset, code, period):
        return self.bars

    def bond_profile(self, code):
        return {"name": "fixture", "status": "active"}


class _Reads:
    def ensure_schema(self):
        pass

    def day_trades(self, source, strategy_id, version, code, day):
        return [{"trade_id": "t1"}]

    def kline_review_context(self, strategy_id, version, code, day, source):
        return {"marks": [{"code": code, "day": day}], "in_pool": True}


def test_kline_review_service_builds_aligned_review_payload():
    day = pd.Timestamp("2026-12-15")
    times = pd.date_range("2026-12-15 09:30", periods=25, freq="5min")
    bars = pd.DataFrame({
        "datetime": times, "open": [10.0] * 25, "high": [11.0] * 25,
        "low": [9.0] * 25, "close": [10.5] * 25, "volume": [100.0] * 25,
    })
    frame = pd.DataFrame({
        "day": [day] * 25, "dt": times,
        "open": [10.0] * 25, "high": [11.0] * 25,
        "low": [9.0] * 25, "close": [10.5] * 25, "volume": [100.0] * 25,
        "k": [50.0] * 25, "d": [50.0] * 25, "j": [50.0] * 25,
        "k15l": [50.0] * 25, "d15l": [50.0] * 25, "j15l": [50.0] * 25,
    })
    def macd(close):
        return {key: pd.Series([1.0] * len(close)) for key in ("dif", "dea", "hist")}
    def rsi(close, period):
        return pd.Series([50.0] * len(close))
    service = StrategySetKlineReviewService(
        market_queries=_Market(bars), read_service=_Reads(),
        bar_minutes=5, index_code="399006",
        in_window=lambda data, days: data,
        make_code_data=lambda *args, **kwargs: SimpleNamespace(frame=frame, name="fixture"),
        macd=macd, rsi=rsi,
    )
    result = service.get_kline("123001", "2026-12-15", "s1", 1, "paper")
    assert result["code"] == "123001"
    assert len(result["times"]) == 25
    assert len(result["ohlc"]) == 25
    assert len(result["indicators"]["rsi"]) == 25
    assert result["trades"][0]["trade_id"] == "t1"
    assert result["in_pool"] is True
