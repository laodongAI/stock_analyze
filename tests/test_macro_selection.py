# -*- coding: utf-8 -*-
"""选券模型契约：模式、缺失因子覆盖率与未知评级不得伪装成中性安全分。"""
import pandas as pd
import pytest

from stock_analysis import macro


def _comparison():
    return pd.DataFrame([
        {"code": "110001", "name": "测试转债A", "price": 108.0, "premium": 12.0,
         "convert_value": 96.0, "amount": 5e7, "stock_chg": 1.2},
        {"code": "110002", "name": "测试转债B", "price": 115.0, "premium": 25.0,
         "convert_value": 92.0, "amount": 2e7, "stock_chg": None},
    ])


def test_selection_profiles_expose_missing_factor_coverage(monkeypatch):
    monkeypatch.setattr(macro, "fetch_comparison", _comparison)
    monkeypatch.setattr(macro, "terms_map", lambda: {})
    snap = {"trend": "neutral", "as_of": "2026-11-17"}

    out = macro.select_bonds(top_n=10, macro=snap, profile="value")
    assert out["profile"] == "value"
    assert out["weights"]["value"] == 0.35
    assert len(out["rows"]) == 2
    for row in out["rows"]:
        assert row["data_coverage"] < 1.0
        assert row["factors"]["safety"] is None
        assert row["factors"]["size"] is None
    # 正股当日涨跌缺失不能伪装成横截面中位数（50分）。
    second = next(row for row in out["rows"] if row["code"] == "110002")
    assert second["factors"]["momentum"] is None


def test_selection_rejects_unknown_profile(monkeypatch):
    monkeypatch.setattr(macro, "fetch_comparison", _comparison)
    with pytest.raises(ValueError, match="选券模式"):
        macro.select_bonds(profile="magic", macro={"trend": "neutral"})

def test_selection_handles_absent_factor_columns(monkeypatch):
    data = _comparison().drop(columns=["stock_chg"])
    monkeypatch.setattr(macro, "fetch_comparison", lambda: data)
    monkeypatch.setattr(macro, "terms_map", lambda: {})
    out = macro.select_bonds(macro={"trend": "neutral"}, profile="adaptive")
    assert len(out["rows"]) == 2
    assert all(row["factors"]["momentum"] is None for row in out["rows"])
