from __future__ import annotations

import pandas as pd
import pytest

from application.services.bond_minute_history import BondMinuteHistoryService


def _frame():
    return pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-14 09:35"]),
        "open": [100.0], "high": [101.0], "low": [99.0],
        "close": [100.5], "volume": [10.0],
    })


def _service(**overrides):
    calls = []
    metadata = {}
    def accumulate(asset, code, period, window, **kwargs):
        result = window("20261214", "20261214")
        metadata.update(kwargs.get("volume_metadata") or {})
        return result
    defaults = {
        "accumulate_minute": accumulate,
        "fetch_eastmoney": lambda *args: calls.append("eastmoney") or _frame(),
        "fetch_akshare": lambda *args: calls.append("akshare") or _frame(),
        "fetch_sina": lambda *args: calls.append("sina") or _frame(),
        "fetch_tencent": lambda *args: calls.append("tencent") or _frame(),
        "validate_frame": lambda frame, source, beg, end: frame,
        "source_unavailable_types": (PermissionError,),
    }
    defaults.update(overrides)
    return BondMinuteHistoryService(**defaults), calls, metadata


def test_bond_minute_history_preserves_primary_provider_and_metadata():
    service, calls, metadata = _service()
    result = service.fetch_page("127080", "5", page_limit=200)
    assert len(result) == 1
    assert calls == ["eastmoney"]
    assert metadata == {
        "source": "eastmoney_push2his", "unit": "手",
        "mode": "per_bar", "period": "5",
    }


def test_bond_minute_history_falls_back_in_order_and_records_actual_source():
    def fail(*args):
        raise RuntimeError("provider unavailable")
    service, calls, metadata = _service(
        fetch_eastmoney=lambda *args: calls.append("eastmoney") or fail(),
        fetch_akshare=lambda *args: calls.append("akshare") or fail(),
        fetch_sina=lambda *args: calls.append("sina") or fail(),
        fetch_tencent=lambda *args: calls.append("tencent") or _frame(),
    )
    result = service.fetch_page("127080", "15")
    assert len(result) == 1
    assert calls == ["eastmoney", "akshare", "sina", "tencent"]
    assert metadata["source"] == "tencent_kline"


def test_bond_minute_history_does_not_bypass_eastmoney_circuit_breaker():
    service, calls, metadata = _service(
        fetch_eastmoney=lambda *args: (_ for _ in ()).throw(PermissionError("blocked")),
    )
    result = service.fetch_page("127080", "1")
    assert len(result) == 1
    assert calls == ["sina"]
    assert metadata["source"] == "sina_kline"


def test_bond_minute_history_rejects_unsupported_period_before_provider_calls():
    service, calls, _ = _service()
    with pytest.raises(ValueError, match="不支持"):
        service.fetch_page("127080", "2")
    assert calls == []
