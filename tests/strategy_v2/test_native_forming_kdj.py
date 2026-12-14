from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar
import pytest

from backend.strategy_v2.application.native_forming_kdj import derive_v1_forming_15m_kdj


TZ = ZoneInfo("Asia/Shanghai")


def bars_for_decision(last_time):
    day1 = datetime(2026, 12, 11, 9, 35, tzinfo=TZ)
    stamps = [day1 + timedelta(minutes=5 * i) for i in range(24)]
    stamps += [
        datetime(2026, 12, 11, 13, 5, tzinfo=TZ) + timedelta(minutes=5 * i)
        for i in range(6)
    ]
    current_day = datetime(2026, 12, 14, 9, 35, tzinfo=TZ)
    cursor = current_day
    while cursor <= last_time:
        stamps.append(cursor)
        cursor += timedelta(minutes=5)
        if cursor.hour == 11 and cursor.minute == 35:
            cursor = datetime(2026, 12, 14, 13, 5, tzinfo=TZ)
    stamps = [stamp for stamp in stamps if stamp <= last_time]
    result = []
    for index, stamp in enumerate(stamps):
        close = 100.0 + index * 0.15 + (index % 5) * 0.07
        result.append(Bar(
            timestamp=stamp, open=close - 0.1, high=close + 0.3,
            low=close - 0.4, close=close, volume=1000.0 + index,
            is_closed=True,
        ))
    return tuple(result)


def derive(last_time):
    rows = bars_for_decision(last_time)
    return derive_v1_forming_15m_kdj(
        bond_5m_bars=rows,
        as_of=last_time,
        source="unit-test",
        source_revision="revision-1",
        price_basis="raw",
    )


def test_pre_phase_uses_forming_bucket_kdj_not_last_completed_15m_kdj():
    result = derive(datetime(2026, 12, 14, 10, 10, tzinfo=TZ))
    assert result["phase"] == "PRE"
    assert result["f15_bars"] == 2
    assert result["f15_close"] is not None
    assert result["__meta__"]["forming_15m"] is True
    assert result["j15l"] != result["c15_j"]


def test_at_phase_uses_completed_15m_kdj_and_previous_completed_state():
    result = derive(datetime(2026, 12, 14, 10, 15, tzinfo=TZ))
    assert result["phase"] == "AT"
    assert result["f15_bars"] == 0
    assert result["f15_close"] is None
    assert result["j15l"] == result["c15_j"]
    assert result["j15l_prev"] == result["c15_j_prev"]


def test_post_phase_starts_new_forming_bucket_after_completed_node():
    result = derive(datetime(2026, 12, 14, 10, 20, tzinfo=TZ))
    assert result["phase"] == "POST"
    assert result["f15_bars"] == 1
    assert result["f15_close"] is not None
    assert result["__meta__"]["forming_15m"] is True


def test_rejects_insufficient_5m_history_for_v1_decision_frame():
    rows = bars_for_decision(datetime(2026, 12, 14, 10, 10, tzinfo=TZ))[-10:]
    try:
        derive_v1_forming_15m_kdj(
            bond_5m_bars=rows,
            as_of=rows[-1].timestamp,
            source="unit-test",
            source_revision="revision-1",
            price_basis="raw",
        )
        assert False, "expected insufficient history"
    except ValueError as exc:
        assert "requires_30_completed_5m_bars" in str(exc)


def test_forming_kdj_matches_v1_decision_frame_golden_vector():
    import pandas as pd
    from stock_analysis.strategy_set_rules import build_decision_frame

    stamp = datetime(2026, 12, 14, 10, 10, tzinfo=TZ)
    bars = bars_for_decision(stamp)
    frame = pd.DataFrame([{
        "datetime": item.timestamp, "open": item.open, "high": item.high,
        "low": item.low, "close": item.close, "volume": item.volume,
    } for item in bars])
    expected = build_decision_frame(frame)
    expected_row = expected.loc[expected["dt"] == pd.Timestamp(stamp)].iloc[-1]
    actual = derive_v1_forming_15m_kdj(
        bond_5m_bars=bars, as_of=stamp, source="unit-test",
        source_revision="revision-1", price_basis="raw",
    )
    for key in ("j15l", "k15l", "d15l", "j15l_prev", "k15l_prev", "d15l_prev",
                "c15_j", "c15_k", "c15_d", "c15_j_prev", "c15_k_prev", "c15_d_prev"):
        assert actual[key] == pytest.approx(float(expected_row[key]), rel=1e-10, abs=1e-10)
