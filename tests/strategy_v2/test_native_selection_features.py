from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.native_selection_features import derive_v1_selection_features
from backend.strategy_v2.application.strategy_domain_parity import compare_strategy_domain
from stock_analysis.strategy_set_rules import build_decision_frame

TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


def make_history(days=14):
    result = []
    date = datetime(2026, 11, 25, tzinfo=TZ).date()
    for _ in range(days):
        while date.weekday() >= 5:
            date += timedelta(days=1)
        for hour, minute, count in ((9, 35, 24), (13, 5, 24)):
            start = datetime(date.year, date.month, date.day, hour, minute, tzinfo=TZ)
            for i in range(count):
                index = len(result)
                close = 100 + index*.015 + 1.1*__import__("math").sin(index/37)
                result.append(Bar(start + timedelta(minutes=5*i), close-.02,
                                  close+.12, close-.12, close, 1000+index, True))
        date += timedelta(days=1)
    return tuple(item for item in result if item.timestamp <= AS_OF)


def test_selection_factors_match_v1_decision_frame_golden_vector():
    bars = make_history()
    frame = pd.DataFrame([{
        "datetime": item.timestamp, "open": item.open, "high": item.high,
        "low": item.low, "close": item.close, "volume": item.volume,
    } for item in bars])
    expected = build_decision_frame(frame).iloc[-1]
    actual = derive_v1_selection_features(
        bond_5m_bars=bars, as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert actual["sel_amount5"] == pytest.approx(float(expected["sel_amount5"]), rel=1e-10)
    assert actual["sel_above_ratio"] == pytest.approx(float(expected["sel_above_ratio"]), rel=1e-10)
    assert actual["sel_hist_days"] == pytest.approx(float(expected["sel_hist_days"]))


def test_selection_factor_provenance_separates_daily_and_15m_sources():
    result = derive_v1_selection_features(
        bond_5m_bars=make_history(), as_of=AS_OF, source="fixture",
        source_revision="r1", price_basis="raw",
    )
    assert result["__meta__"]["feature_provenance"]["sel_amount5"]["timeframe"] == "1d"
    assert result["__meta__"]["feature_provenance"]["sel_above_ratio"]["timeframe"] == "15m"



def test_selection_domain_parity_harness_records_same_frozen_v1_v2_input():
    bars = make_history()
    frame = pd.DataFrame([{
        "datetime": item.timestamp, "open": item.open, "high": item.high,
        "low": item.low, "close": item.close, "volume": item.volume,
    } for item in bars])
    frozen = {
        "bond_5m": frame, "as_of": AS_OF,
        "source": "fixture", "source_revision": "r1", "price_basis": "raw",
    }

    def v1_runner(payload):
        row = build_decision_frame(payload["bond_5m"]).iloc[-1]
        return {
            "sel_amount5": round(float(row["sel_amount5"]), 2),
            "sel_above_ratio": round(float(row["sel_above_ratio"]), 10),
            "sel_hist_days": float(row["sel_hist_days"]),
        }

    def v2_runner(payload):
        bars_ = tuple(Bar(
            pd.Timestamp(row["datetime"]).to_pydatetime(),
            float(row["open"]), float(row["high"]), float(row["low"]),
            float(row["close"]), float(row["volume"]), True,
        ) for row in payload["bond_5m"].to_dict(orient="records"))
        result = derive_v1_selection_features(
            bond_5m_bars=bars_, as_of=payload["as_of"],
            source=payload["source"], source_revision=payload["source_revision"],
            price_basis=payload["price_basis"],
        )
        return {
            "sel_amount5": round(float(result["sel_amount5"]), 2),
            "sel_above_ratio": round(float(result["sel_above_ratio"]), 10),
            "sel_hist_days": float(result["sel_hist_days"]),
        }

    report = compare_strategy_domain(
        "selection", inputs=frozen, v1_runner=v1_runner, v2_runner=v2_runner,
    )
    assert report["same_input"] is True
    assert report["input_sha256"]
    assert report["status"] == "parity", report["differences"]
