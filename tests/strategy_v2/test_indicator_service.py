from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from backend.strategy_v2.indicators import Bar, IndicatorRequest, IndicatorService
from stock_analysis.indicators import atr, kdj, macd, rsi


def _sample(count: int = 80) -> tuple[Bar, ...]:
    start = datetime(2026, 1, 5, 9, 30, tzinfo=timezone.utc)
    result = []
    close = 100.0
    for i in range(count):
        close += ((i % 7) - 3) * 0.17 + 0.04
        result.append(Bar(
            timestamp=start + timedelta(minutes=5 * i),
            open=close - 0.08, high=close + 0.65 + (i % 3) * 0.03,
            low=close - 0.55, close=close, volume=1000.0 + i * 13,
        ))
    return tuple(result)


def _request(bars: tuple[Bar, ...]) -> IndicatorRequest:
    return IndicatorRequest(
        symbol="123001", market="CB", timeframe="5m", bars=bars,
        as_of=max(b.timestamp for b in bars), source="test-fixture",
        source_revision="fixture-v1", price_basis="raw",
    )


def test_v2_latest_indicators_match_v1_formula_compatibility() -> None:
    bars = _sample()
    frame = pd.DataFrame(
        {"open": [b.open for b in bars], "high": [b.high for b in bars],
         "low": [b.low for b in bars], "close": [b.close for b in bars],
         "volume": [b.volume for b in bars]},
        index=[b.timestamp for b in bars],
    )
    snapshot = IndicatorService().calculate(_request(bars))
    old_macd, old_kdj, old_rsi = macd(frame["close"]), kdj(frame), rsi(frame["close"], 14)
    assert snapshot.values["macd_dif"].value == pytest.approx(old_macd["dif"].iloc[-1], abs=1e-10)
    assert snapshot.values["macd_dea"].value == pytest.approx(old_macd["dea"].iloc[-1], abs=1e-10)
    assert snapshot.values["macd_hist"].value == pytest.approx(old_macd["hist"].iloc[-1], abs=1e-10)
    assert snapshot.values["kdj_k"].value == pytest.approx(old_kdj["k"].iloc[-1], abs=1e-10)
    assert snapshot.values["kdj_d"].value == pytest.approx(old_kdj["d"].iloc[-1], abs=1e-10)
    assert snapshot.values["kdj_j"].value == pytest.approx(old_kdj["j"].iloc[-1], abs=1e-10)
    assert snapshot.values["rsi"].value == pytest.approx(old_rsi.iloc[-1], abs=1e-10)
    assert snapshot.values["atr"].value == pytest.approx(atr(frame).iloc[-1], abs=1e-10)
    for key, series in (
        ("macd_dif", old_macd["dif"]), ("macd_dea", old_macd["dea"]),
        ("macd_hist", old_macd["hist"]), ("kdj_k", old_kdj["k"]),
        ("kdj_d", old_kdj["d"]), ("kdj_j", old_kdj["j"]),
        ("rsi", old_rsi), ("atr", atr(frame)),
    ):
        actual = [item.value for item in snapshot.history[key]]
        expected = series.tolist()
        for left, right in zip(actual, expected, strict=True):
            if pd.isna(right):
                assert left is None
            else:
                assert left == pytest.approx(float(right), abs=1e-10)


def test_future_bar_is_rejected_and_unclosed_tail_is_excluded() -> None:
    bars = _sample(10)
    future = Bar(bars[-1].timestamp + timedelta(minutes=5), 1, 2, 0.5, 1, 10)
    with pytest.raises(ValueError, match="future bar"):
        future_request = IndicatorRequest("123001", "CB", "5m", bars + (future,),
            bars[-1].timestamp, "test-fixture", "fixture-v1", "raw")
        IndicatorService().calculate(future_request)

    open_tail = Bar(**{**{k: getattr(bars[-1], k) for k in
        ("timestamp", "open", "high", "low", "close", "volume")}, "is_closed": False})
    req = IndicatorRequest("123001", "CB", "5m", bars[:-1] + (open_tail,),
        bars[-1].timestamp, "test-fixture", "fixture-v1", include_unclosed_tail=True)
    result = IndicatorService().calculate(req)
    assert result.bars_used == len(bars) - 1
    assert result.bar_timestamp == bars[-2].timestamp


def test_duplicate_or_out_of_order_bars_are_rejected() -> None:
    bars = _sample(5)
    with pytest.raises(ValueError, match="strictly time ordered"):
        IndicatorService().calculate(_request((bars[0], bars[2], bars[1])))


def test_empty_and_warmup_states_are_explicit() -> None:
    bars = _sample(4)
    snapshot = IndicatorService().calculate(_request(bars))
    assert snapshot.validity == "warmup"
    assert not snapshot.warmup_complete
    empty_request = IndicatorRequest("123001", "CB", "5m", (), bars[-1].timestamp,
        "test-fixture", "fixture-v1")
    empty = IndicatorService().calculate(empty_request)
    assert empty.validity == "missing"
    assert empty.bar_timestamp is None


def test_zero_volume_ratio_is_invalid_not_infinite() -> None:
    bars = tuple(Bar(b.timestamp, b.open, b.high, b.low, b.close, 0.0) for b in _sample(30))
    snapshot = IndicatorService().calculate(_request(bars))
    assert not snapshot.values["volume_ratio"].valid
    assert snapshot.values["volume_ratio"].value is None


def test_indicator_warmup_boundary_is_explicit_at_macd_signal_window() -> None:
    service = IndicatorService()
    short = service.calculate(_request(_sample(34)))
    complete = service.calculate(_request(_sample(35)))
    assert short.validity == "warmup"
    assert short.warmup_complete is False
    assert complete.validity == "valid"
    assert complete.warmup_complete is True


def test_trusted_volume_ratio_distinguishes_zero_current_volume_from_zero_baseline() -> None:
    bars = _sample(40)
    metadata = {"source": "eastmoney_push2his", "unit": "手",
                "mode": "per_bar", "period": "5"}

    # A zero current bar with a positive rolling baseline is a valid ratio of 0.
    mixed = tuple(
        Bar(b.timestamp, b.open, b.high, b.low, b.close,
            0.0 if i == len(bars) - 1 else b.volume)
        for i, b in enumerate(bars)
    )
    base = _request(mixed)
    trusted = IndicatorRequest(
        base.symbol, base.market, base.timeframe, base.bars, base.as_of,
        base.source, base.source_revision, base.price_basis,
        volume_metadata=metadata,
    )
    result = IndicatorService().calculate(trusted)
    assert result.values["volume_ratio"].valid
    assert result.values["volume_ratio"].value == pytest.approx(0.0)

    # An all-zero rolling baseline has no denominator and must remain invalid.
    zero_bars = tuple(
        Bar(b.timestamp, b.open, b.high, b.low, b.close, 0.0) for b in bars
    )
    zero_base = _request(zero_bars)
    zero_request = IndicatorRequest(
        zero_base.symbol, zero_base.market, zero_base.timeframe, zero_base.bars,
        zero_base.as_of, zero_base.source, zero_base.source_revision,
        zero_base.price_basis, volume_metadata=metadata,
    )
    zero_result = IndicatorService().calculate(zero_request)
    assert zero_result.values["volume_ratio"].valid is False
    assert zero_result.values["volume_ratio"].value is None


def test_untrusted_volume_metadata_never_produces_a_volume_ratio() -> None:
    base = _request(_sample(40))
    for metadata in (
        {"source": "unknown", "unit": "手", "mode": "per_bar", "period": "5"},
        {"source": "eastmoney_push2his", "unit": "股", "mode": "per_bar", "period": "5"},
        {"source": "eastmoney_push2his", "unit": "手", "mode": "cumulative", "period": "5"},
        {"source": "eastmoney_push2his", "unit": "手", "mode": "per_bar", "period": "15"},
    ):
        request = IndicatorRequest(
            base.symbol, base.market, base.timeframe, base.bars, base.as_of,
            base.source, base.source_revision, base.price_basis,
            volume_metadata=metadata,
        )
        result = IndicatorService().calculate(request)
        assert result.values["volume_ratio"].valid is False
        assert result.values["volume_ratio"].value is None


def test_feature_payload_carries_point_in_time_provenance() -> None:
    snapshot = IndicatorService().calculate(_request(_sample()))
    features = snapshot.as_features(fresh=True)
    assert features["timeframe"] == "5m"
    assert features["__meta__"]["closed_bar"] is True
    assert features["__meta__"]["fresh"] is True
    assert features["__meta__"]["source_revision"] == "fixture-v1"
    assert features["__meta__"]["feature_units"]["macd_hist"] == "price"


def test_stock_bond_relative_strength_uses_only_aligned_closed_bars() -> None:
    bond = _sample(4)
    stock_closes = tuple(b.close * (1.0 + i * 0.01) for i, b in enumerate(bond))
    stock = tuple(Bar(b.timestamp, min(b.open, close), max(b.high, close + 0.1),
                      min(b.low, close - 0.1), close, b.volume, b.is_closed)
                  for b, close in zip(bond, stock_closes, strict=True))
    snapshot = IndicatorService(relative_period=1).calculate(_request(bond), stock_bars=stock)
    expected = (bond[-1].close / bond[-2].close - 1.0) - (stock[-1].close / stock[-2].close - 1.0)
    assert snapshot.values["stock_bond_relative_strength"].value == pytest.approx(expected)
    assert len(snapshot.history["stock_bond_relative_strength"]) == len(bond)


def test_volume_ratio_requires_matching_source_unit_mode_and_period() -> None:
    bars = _sample(40)
    base = _request(bars)
    trusted = IndicatorRequest(
        base.symbol, base.market, base.timeframe, base.bars, base.as_of,
        base.source, base.source_revision, base.price_basis,
        volume_metadata={"source": "eastmoney_push2his", "unit": "手",
                         "mode": "per_bar", "period": "5"},
    )
    snapshot = IndicatorService().calculate(trusted)
    assert snapshot.values["volume_ratio"].valid
    invalid_metadata = IndicatorRequest(
        base.symbol, base.market, base.timeframe, base.bars, base.as_of,
        base.source, base.source_revision, base.price_basis,
        volume_metadata={"source": "unknown", "unit": "手", "mode": "per_bar", "period": "5"},
    )
    invalid = IndicatorService().calculate(invalid_metadata)
    assert not invalid.values["volume_ratio"].valid

def test_equivalent_timezone_timestamps_are_treated_as_duplicate_bars() -> None:
    bars = _sample(3)
    same_instant_different_offset = bars[0].timestamp.astimezone(
        timezone(timedelta(hours=8))
    )
    duplicate = Bar(
        same_instant_different_offset, bars[1].open, bars[1].high,
        bars[1].low, bars[1].close, bars[1].volume,
    )
    with pytest.raises(ValueError, match="strictly time ordered"):
        IndicatorService().calculate(_request((bars[0], duplicate, bars[2])))


def test_stock_relative_strength_does_not_stretch_across_missing_stock_bar() -> None:
    bond = _sample(4)
    stock = tuple(
        Bar(b.timestamp, b.open, b.high, b.low, b.close * (1.0 + i * 0.01),
            b.volume, b.is_closed)
        for i, b in enumerate(bond) if i != 2
    )
    snapshot = IndicatorService(relative_period=1).calculate(
        _request(bond), stock_bars=stock
    )
    # The latest stock Bar is two bond intervals after the prior aligned stock
    # Bar. A one-bar relative-strength value must not silently span that gap.
    value = snapshot.values["stock_bond_relative_strength"]
    assert value.valid is False
    assert value.value is None
    assert snapshot.history["stock_bond_relative_strength"][-1].valid is False



@pytest.mark.parametrize("field", ["open", "high", "low", "close"])
def test_indicator_service_rejects_non_positive_bond_prices(field: str) -> None:
    bars = list(_sample(40))
    first = bars[0]
    values = {
        "open": first.open, "high": first.high, "low": first.low,
        "close": first.close, "volume": first.volume,
    }
    values[field] = 0.0
    bars[0] = Bar(first.timestamp, **values)
    with pytest.raises(ValueError, match="OHLC prices must be positive"):
        IndicatorService().calculate(_request(tuple(bars)))


def test_indicator_service_rejects_non_positive_aligned_stock_prices() -> None:
    bond = _sample(40)
    stock = list(_sample(40))
    first = stock[0]
    stock[0] = Bar(
        first.timestamp, 0.0, first.high, first.low, first.close, first.volume,
    )
    with pytest.raises(ValueError, match="stock OHLC prices must be positive"):
        IndicatorService().calculate(_request(bond), stock_bars=tuple(stock))


def test_indicator_contract_rejects_invalid_bar_values_at_construction():
    stamp = datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="finite numbers"):
        Bar(stamp, 100, float("nan"), 99, 100, 1000)
    with pytest.raises(ValueError, match="OHLC range"):
        Bar(stamp, 100, 99, 98, 101, 1000)
    with pytest.raises(ValueError, match="volume cannot be negative"):
        Bar(stamp, 100, 101, 99, 100, -1)
    with pytest.raises(ValueError, match="timezone-aware"):
        Bar(datetime(2026, 1, 1, 9, 30), 100, 101, 99, 100, 1000)


def test_indicator_request_freezes_volume_provenance_and_rejects_partial_metadata():
    bars = _sample(3)
    metadata = {"source": "eastmoney_push2his", "unit": "手", "mode": "per_bar", "period": "5"}
    request = IndicatorRequest(
        "123001", "CB", "5m", bars, bars[-1].timestamp,
        "test-fixture", "fixture-v1", volume_metadata=metadata,
    )
    metadata["source"] = "tampered"
    assert request.volume_metadata["source"] == "eastmoney_push2his"
    with pytest.raises(TypeError):
        request.volume_metadata["source"] = "tampered"
    with pytest.raises(ValueError, match="requires source, unit, mode and period"):
        IndicatorRequest(
            "123001", "CB", "5m", bars, bars[-1].timestamp,
            "test-fixture", "fixture-v1", volume_metadata={"unit": "手"},
        )


def test_indicator_request_allows_only_a_single_unclosed_final_tail():
    bars = _sample(3)
    open_tail = Bar(
        bars[-1].timestamp + timedelta(minutes=5),
        bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close,
        bars[-1].volume, False,
    )
    open_first = Bar(
        bars[0].timestamp, bars[0].open, bars[0].high, bars[0].low,
        bars[0].close, bars[0].volume, False,
    )
    with pytest.raises(ValueError, match="optional final tail"):
        IndicatorRequest(
            "123001", "CB", "5m", (open_first, bars[1]),
            bars[1].timestamp, "test-fixture", "fixture-v1",
            include_unclosed_tail=True,
        )
    request = IndicatorRequest(
        "123001", "CB", "5m", bars + (open_tail,), open_tail.timestamp,
        "test-fixture", "fixture-v1", include_unclosed_tail=True,
    )
    assert request.bars[-1].is_closed is False


def test_indicator_request_rejects_invalid_timeframe_and_unclosed_tail_by_default():
    bars = _sample(3)
    with pytest.raises(ValueError, match="timeframe"):
        IndicatorRequest(
            "123001", "CB", "0m", bars, bars[-1].timestamp,
            "test-fixture", "fixture-v1",
        )
    open_tail = Bar(
        bars[-1].timestamp + timedelta(minutes=5),
        bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close,
        bars[-1].volume, False,
    )
    with pytest.raises(ValueError, match="optional final tail"):
        IndicatorRequest(
            "123001", "CB", "5m", bars + (open_tail,), open_tail.timestamp,
            "test-fixture", "fixture-v1",
        )


def test_indicator_golden_vector_v1_compatibility_is_stable():
    start = datetime(2026, 6, 1, 9, 30, tzinfo=timezone.utc)
    bars = tuple(
        Bar(
            timestamp=start + timedelta(minutes=5 * index),
            open=100.0 + index * 0.5,
            high=101.0 + index * 0.5,
            low=99.0 + index * 0.5,
            close=100.0 + index * 0.5,
            volume=1000.0 + index * 10.0,
        )
        for index in range(35)
    )
    request = IndicatorRequest(
        "123255", "CB", "5m", bars, bars[-1].timestamp,
        "golden-vector", "golden-2026-06-01-v1", volume_metadata={
            "source": "eastmoney_push2his", "unit": "手",
            "mode": "per_bar", "period": "5",
        },
    )
    snapshot = IndicatorService().calculate(request)
    expected = {
        "macd_dif": 3.0528556351131755,
        "macd_dea": 2.8608262069244854,
        "macd_hist": 0.38405885637738013,
        "kdj_k": 83.33320940375276,
        "kdj_d": 83.33198125980796,
        "kdj_j": 83.33566569164236,
        "rsi": 50.0,
        "atr": 2.0,
        "volume_sma": 1245.0,
        "volume_ratio": 1.0763052208835342,
        "change_pct": 0.0042918454935623185,
        "ma5": 116.0,
        "ma10": 114.75,
        "ma20": 112.25,
        "ema12": 114.25938879833431,
        "ema26": 111.20653316322114,
    }
    assert snapshot.validity == "valid"
    assert snapshot.bars_used == 35
    for key, value in expected.items():
        assert snapshot.values[key].valid is True
        assert snapshot.values[key].value == pytest.approx(value, abs=1e-11)


def test_indicator_request_preserves_daily_timeframe_alias():
    bars = _sample(3)
    request = IndicatorRequest(
        "123001", "CB", "daily", bars, bars[-1].timestamp,
        "test-fixture", "daily-v1",
    )
    assert request.timeframe == "daily"
