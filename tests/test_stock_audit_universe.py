import pandas as pd
import pytest

from stock_analysis import data_audit as audit


def test_audit_and_backfill_share_unique_active_stock_codes(monkeypatch):
    universe = pd.DataFrame({"stock_code": [" 000001 ", "000001", "600002", None, "", "000000", "bad"]})
    monkeypatch.setattr(audit.store, "load_universe", lambda: universe)
    assert audit._stock_codes_expected() == ["000001", "600002"]
    assert audit._minute_expected_universe("stock") == 2
    monkeypatch.setattr(audit.store, "load_universe", lambda: pd.DataFrame())
    assert audit._minute_expected_universe("stock") == 0


def test_failed_audit_does_not_lock_next_backfill(monkeypatch):
    monkeypatch.setattr(audit, "_backfill_state", {"running": False})
    monkeypatch.setattr(audit, "audit_all", lambda: {
        "categories": [{"key": "stock_5min", "expected_per_day": 0}]})
    with pytest.raises(ValueError, match="清单"):
        audit.start_backfill("stock_5min")
    assert not audit.backfill_status()["running"]
