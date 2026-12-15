import pandas as pd
import pytest

from application.services.macd_exit_comparison import MacdExitComparisonService


class _Reads:
    def __init__(self, frame):
        self.frame = frame

    def load_minute_page(self, *args, **kwargs):
        return self.frame

    def get_bond_name(self, code):
        return "fixture"


def test_macd_exit_comparison_uses_complete_higher_bars_and_preserves_metadata():
    stamps = pd.date_range("2026-12-01 09:30", periods=60, freq="5min")
    frame = pd.DataFrame({
        "datetime": stamps, "volume_source": ["trusted"] * 60,
    })
    calls = {}
    def resample(primary, minutes):
        calls["resample_minutes"] = minutes
        return primary.copy()
    def complete(primary, higher, *, base_bars):
        calls["base_bars"] = base_bars
        return higher
    def compare(primary, higher, **kwargs):
        calls["compare_kwargs"] = kwargs
        return {"metrics": {"trades": 2}}
    service = MacdExitComparisonService(
        backtest_reads=_Reads(frame), resample_minute=resample,
        complete_higher_bars=complete, run_comparison=compare,
    )
    result = service.run("123001", {})
    assert calls["resample_minutes"] == 30
    assert calls["base_bars"] == 6
    assert calls["compare_kwargs"]["name"] == "fixture"
    assert result["data_source"] == "local_minute_bar"
    assert result["volume_quality"]["5m_trusted_ratio"] == 1.0


def test_macd_exit_comparison_rejects_non_five_minute_period():
    service = MacdExitComparisonService(
        backtest_reads=_Reads(pd.DataFrame()), resample_minute=lambda *args: None,
        complete_higher_bars=lambda *args, **kwargs: None,
        run_comparison=lambda *args, **kwargs: {},
    )
    with pytest.raises(ValueError, match="固定使用5分钟"):
        service.run("123001", {"period": "15"})
