from datetime import datetime
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.cb15m_entry_gate import evaluate_cb15m_entry_gate


def test_15m_gate_reports_indicators_but_never_trusts_legacy_time_or_authorizes():
    bars = []
    for index in range(40):
        bars.append({
            "time": f"2026-12-28 10:{index:02d}:00",
            "ohlc": [100.0, 100.2, 99.8, 100.4],
            "volume": 1000.0,
            "ratio": 1.4,
            "baseline": 700.0,
            "dif": 0.12,
            "dea": 0.08,
            "hist": 0.08,
            "k": 18.0,
            "d": 22.0,
            "j": 10.0,
        })
    result = evaluate_cb15m_entry_gate(
        market_payload={
            "asset": "bond", "code": "123001", "period": "15",
            "bars": bars, "as_of": bars[-1]["time"], "basis": "closed_bar",
        },
        code="123001",
        now=datetime(2026, 12, 28, 10, 20, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "PARTIAL"
    assert result["decision"] == "UNKNOWN"
    assert result["time_semantics"] == "LEGACY_BAR_TIME_ONLY"
    assert result["indicators"]["macd_dif"] == 0.12
    assert result["indicators"]["kdj_k"] == 18.0
    assert result["indicators"]["volume_ratio"] == 1.4
    assert "verified_provider_contract" in result["missing_fields"]
    assert "independent_risk_assessment" in result["missing_fields"]
    assert "account_risk_budget" in result["missing_fields"]


def test_15m_gate_with_no_bars_is_unknown_and_lists_indicator_gaps():
    result = evaluate_cb15m_entry_gate(market_payload={}, code="123001")
    assert result["data_status"] == "UNKNOWN"
    assert result["decision"] == "UNKNOWN"
    assert result["ohlcv"]["close"] is None
    assert "MACD" in result["missing_fields"]
    assert "KDJ" in result["missing_fields"]
    assert "volume_confirmation" in result["missing_fields"]


def test_15m_route_uses_server_intraday_reader_and_returns_unknown_on_untrusted_contract():
    from api.v1.routers.risk import entry_gate_15m

    calls = []
    def query(asset, code, period):
        calls.append((asset, code, period))
        return {
            "asset": asset, "code": code, "period": period,
            "bars": [{"time": "2026-12-28 10:00:00", "ohlc": [100, 101, 99, 102],
                      "dif": 0.1, "dea": 0.05, "hist": 0.1,
                      "k": 20, "d": 25, "j": 10, "ratio": 1.2, "baseline": 1000}],
            "as_of": "2026-12-28 10:00:00", "basis": "closed_bar",
        }

    result = entry_gate_15m(code="123001", query=query)
    assert calls == [("bond", "123001", "15")]
    assert result["decision"] == "UNKNOWN"
    assert result["provider"] is None
    assert result["time_semantics"] == "LEGACY_BAR_TIME_ONLY"


def test_15m_route_degrades_to_unknown_when_intraday_reader_fails():
    from api.v1.routers.risk import entry_gate_15m

    def fail(*args):
        raise OSError("private path detail")

    result = entry_gate_15m(code="123001", query=fail)
    assert result["decision"] == "UNKNOWN"
    assert "INTRADAY_SOURCE_UNAVAILABLE" in result["reason_codes"]
    assert "private path detail" not in str(result)
