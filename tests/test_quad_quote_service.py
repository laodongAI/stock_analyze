from concurrent.futures import Future

import pandas as pd

from application.services.quad_quote_service import QuadQuoteService


class _ImmediateExecutor:
    def submit(self, callback):
        future = Future()
        try:
            future.set_result(callback())
        except Exception as exc:
            future.set_exception(exc)
        return future


class _Cache:
    def is_trading_time(self):
        return True


def test_quad_quote_service_assembles_four_charts_and_parallel_info():
    comparison = pd.DataFrame([{
        "code": "123001", "name": "fixture-bond", "stock_code": "000001",
        "stock_name": "fixture-stock", "premium": 1.2, "convert_value": 101.0,
        "convert_price": 98.0, "stock_chg": 0.5, "stock_price": 10.0,
        "price": 120.0, "chg_pct": 0.8,
    }])
    bars = pd.DataFrame({"close": [10.0] * 6})
    def page(*args):
        return bars, {"cursor": None}
    service = QuadQuoteService(
        fetch_comparison=lambda: comparison,
        fetch_bond_spot=lambda: pd.DataFrame(),
        bond_stock_mapping=lambda code: {},
        fetch_bond_kline_initial_page=page,
        fetch_index_kline_initial_page=page,
        fetch_stock_kline_initial_page=page,
        fetch_stock_industry=lambda code: "electronics",
        fetch_sector_daily=lambda industry: pd.DataFrame({"close": [1, 2, 3, 4, 5, 6]}),
        match_sector=lambda industry: "electronics-sector",
        fetch_attribution=lambda code, stock_code: {"ok": True},
        chart_payload=lambda frame, **kwargs: {"bar_count": len(frame)},
        index_states=lambda period: {"sh_ok": True},
        sig_params=lambda period: {},
        chart_pool=_ImmediateExecutor(), max_bars_by_period={"15": 800},
        quote_cache=_Cache(), logger=__import__("logging").getLogger("quad-test"),
    )
    result = service.build("123001", "15")
    assert result["info"]["bond_name"] == "fixture-bond"
    assert result["info"]["sector"] == "electronics-sector"
    assert result["info"]["attribution"]["ok"] is True
    assert set(result["charts"]) == {"bond", "sh", "cyb", "stock"}
    assert result["market"] == {"sh_ok": True}
    assert result["trading"] is True
