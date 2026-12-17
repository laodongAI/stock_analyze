from __future__ import annotations

import pandas as pd

from application.services.quad_tail_query import QuadTailQueryService


class _Pool:
    def submit(self, function):
        class _Future:
            def result(self):
                return function()
        return _Future()


def test_quad_tail_query_returns_bounded_tail_for_bond_indices_and_stock():
    comparison = pd.DataFrame([{
        "code": "123001", "price": 101.2, "chg_pct": 1.2,
        "stock_price": 10.5, "stock_chg": 0.8, "stock_code": "600001",
    }])
    calls = []

    def tail(asset, code, period):
        calls.append((asset, code, period))
        return f"{asset}:{code}:{period}"

    service = QuadTailQueryService(
        fetch_comparison=lambda: comparison,
        fetch_bond_tail=lambda code, period: tail("bond", code, period),
        fetch_index_tail=lambda code, period: tail("index", code, period),
        fetch_stock_tail=lambda code, period: tail("stock", code, period),
        chart_tail=lambda frame, key: {"key": key, "last": frame},
        chart_pool=_Pool(), is_trading_time=lambda: True,
    )

    result = service.query("123001", "15")

    assert result["info"] == {
        "bond_price": 101.2, "bond_chg": 1.2,
        "stock_price": 10.5, "stock_chg": 0.8,
    }
    assert set(result["charts"]) == {"bond", "sh", "cyb", "stock"}
    assert result["charts"]["bond"]["last"] == "bond:123001:15"
    assert result["charts"]["stock"]["last"] == "stock:600001:15"
    assert result["trading"] is True
    assert calls == [
        ("bond", "123001", "15"),
        ("index", "000001", "15"),
        ("index", "399006", "15"),
        ("stock", "600001", "15"),
    ]


def test_quad_tail_query_keeps_missing_stock_and_failed_chart_local():
    comparison = pd.DataFrame([{
        "code": "123001", "price": float("nan"), "chg_pct": None,
        "stock_price": None, "stock_chg": None, "stock_code": None,
    }])

    def index_tail(code, period):
        if code == "399006":
            raise RuntimeError("index unavailable")
        return code

    service = QuadTailQueryService(
        fetch_comparison=lambda: comparison,
        fetch_bond_tail=lambda code, period: code,
        fetch_index_tail=index_tail,
        fetch_stock_tail=lambda code, period: code,
        chart_tail=lambda frame, key: {"key": key},
        chart_pool=_Pool(), is_trading_time=lambda: False,
    )

    result = service.query("123001", "5")

    assert result["info"]["bond_price"] is None
    assert set(result["charts"]) == {"bond", "sh", "cyb"}
    assert result["charts"]["cyb"] is None
    assert result["trading"] is False
