import pandas as pd

from application.services.bond_detail_query import BondDetailNotFoundError, BondDetailQueryService


class NullLogger:
    def warning(self, *args, **kwargs):
        pass


def test_bond_detail_query_builds_payload_and_uses_legacy_cache_key():
    frame = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-15 09:31", "2026-12-15 09:32"]),
        "open": [100.0, 101.0],
        "close": [101.0, 102.0],
        "low": [99.0, 100.0],
        "high": [102.0, 103.0],
        "volume": [1000, 1200],
    })
    signals = pd.DataFrame({
        "turn_up": [True, False],
        "turn_dn": [False, False],
        "entry": [False, True],
        "bottom": [False, False],
        "stag_bull": [False, False],
        "stag_bear": [False, False],
    })
    indicator = pd.DataFrame({"dif": [0.1, 0.2], "dea": [0.0, 0.1], "hist": [0.1, 0.1]})
    kdj_values = pd.DataFrame({"k": [20, 30], "d": [25, 28], "j": [10, 34]})
    stock = frame.assign(close=[10.0, 10.2])
    seen = {}

    service = BondDetailQueryService(
        fetch_bond_kline=lambda code, period: frame,
        fetch_stock_spot=lambda code: {"code": code, "price": 10.2},
        bond_stock_mapping=lambda code: {"bond_name": "测试转债", "stock_code": "600000"},
        fetch_stock_kline=lambda code, period: stock,
        daily_params=object(),
        minute_params=object(),
        build_signals=lambda data, params: signals,
        macd=lambda close: indicator,
        kdj=lambda data: kdj_values,
        index_states=lambda period: {"sh_ok": True},
        cache_age=lambda key: seen.setdefault("cache_key", key) or 12,
        logger=NullLogger(),
    )

    result = service.query("123456", "15")

    assert result["info"]["name"] == "测试转债"
    assert result["info"]["stock_code"] == "600000"
    assert result["bars"] == 2
    assert result["marks"] == [
        {"i": 0, "type": "turn_up", "text": "底部拐点"},
        {"i": 1, "type": "entry", "text": "买入信号"},
    ]
    assert result["bond_pct"] == [0.0, 0.99]
    assert result["market"] == {"sh_ok": True}
    assert seen["cache_key"] == "bond_rs_123456_15"


def test_bond_detail_query_returns_lookup_error_for_missing_bars():
    service = BondDetailQueryService(
        fetch_bond_kline=lambda code, period: pd.DataFrame(),
        fetch_stock_spot=lambda code: None,
        bond_stock_mapping=lambda code: {},
        fetch_stock_kline=lambda code, period: pd.DataFrame(),
        daily_params=object(),
        minute_params=object(),
        build_signals=lambda data, params: pd.DataFrame(),
        macd=lambda close: pd.DataFrame(),
        kdj=lambda data: pd.DataFrame(),
        index_states=lambda period: {},
        cache_age=lambda key: None,
        logger=NullLogger(),
    )

    try:
        service.query("123456", "15")
    except BondDetailNotFoundError as exc:
        assert "无K线数据" in str(exc)
    else:
        raise AssertionError("empty bond bars should return a not-found result")
