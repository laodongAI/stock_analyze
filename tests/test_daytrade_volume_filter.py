import numpy as np

from stock_analysis.backtest import _volume_confirmed


def test_volume_filter_disabled_always_allows_entry():
    assert _volume_confirmed(100.0, 150.0, enabled=False)
    assert _volume_confirmed(100.0, float("nan"), enabled=False)


def test_volume_filter_enabled_requires_120_percent_of_average():
    assert _volume_confirmed(120.0, 100.0, enabled=True)
    assert not _volume_confirmed(119.99, 100.0, enabled=True)
    assert not _volume_confirmed(100.0, float("nan"), enabled=True)
