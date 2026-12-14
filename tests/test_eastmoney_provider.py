from __future__ import annotations

from contextlib import nullcontext

import pandas as pd
from infrastructure.market_data import http_client

from application.ports.market_data import MarketDataProvider
from infrastructure.market_data.providers import eastmoney
from infrastructure.market_data.providers.registry import get_market_data_provider


def test_eastmoney_provider_is_registered_and_conforms_to_shared_contract():
    provider = get_market_data_provider("eastmoney")
    assert provider is eastmoney.provider
    assert isinstance(provider, MarketDataProvider)
    assert provider.stock_symbol("600000") == "sh600000"
    assert provider.bond_symbol("123001") == "sz123001"
    assert provider.bond_symbol("113001") == "sh113001"


def test_eastmoney_kline_normalizes_wire_order_and_time(monkeypatch):
    calls = []

    def fake_get_json(path, params, **kwargs):
        calls.append((path, params, kwargs))
        return {"data": {"klines": ["2026-12-14 09:35,10,11,12,9,100"]}}

    monkeypatch.setattr(eastmoney, "em_get_json", fake_get_json)
    frame = eastmoney.em_kline("0.123001", "5")

    assert calls[0][0] == "/api/qt/stock/kline/get"
    assert calls[0][1]["secid"] == "0.123001"
    assert list(frame.columns) == ["datetime", "open", "close", "high", "low", "volume"]
    assert frame.iloc[0]["open"] == 10
    assert frame.iloc[0]["close"] == 11
    assert frame.iloc[0]["high"] == 12
    assert frame.iloc[0]["low"] == 9
    assert frame.iloc[0]["volume"] == 100


def test_eastmoney_quote_adapter_normalizes_stock_bond_and_index_fields(monkeypatch):
    calls = []

    def fake_get_json(path, params, **kwargs):
        calls.append((path, params, kwargs))
        return {"data": {"diff": [
            {"f12": "600000", "f13": 1, "f14": "浦发银行", "f2": "10.5",
             "f3": "1.2", "f5": "100", "f6": "105000", "f15": "10.6",
             "f16": "10.1", "f17": "10.2", "f18": "10.3"},
            {"f12": "123001", "f13": 0, "f14": "测试转债", "f2": "120",
             "f3": "2.0", "f5": "200", "f6": "240000", "f15": "121",
             "f16": "118", "f17": "119", "f18": "117"},
            {"f12": "000001", "f13": 1, "f14": "上证指数", "f2": "3200",
             "f3": "1.2", "f5": "300", "f6": "960000", "f15": "3210",
             "f16": "3190", "f17": "3195", "f18": "3162"},
        ]}}

    monkeypatch.setattr(eastmoney, "em_get_json", fake_get_json)
    raw = eastmoney.quotes(["sh600000", "sz123001"])
    assert calls[0][0] == "/api/qt/ulist.np/get"
    assert calls[0][1]["secids"] == "1.600000,0.123001"
    assert "f13" in calls[0][1]["fields"].split(",")
    assert raw["sh600000"]["prev_close"] == 10.3
    assert raw["sz123001"]["volume"] == 200

    bonds = eastmoney.bond_quotes(["123001"])
    assert list(bonds["code"]) == ["123001"]
    assert float(bonds.iloc[0]["volume"]) == 200

    stocks = eastmoney.stock_quotes(["600000"])
    assert stocks["600000"]["price"] == 10.5

    indices = eastmoney.index_quotes(["sh000001"])
    assert indices["sh000001"]["chg_pct"] == 1.2


def test_eastmoney_minute_window_preserves_requested_date_window(monkeypatch):
    captured = {}

    def fake_em_kline(secid, klt, fq="1", beg="0", end="20500000", priority="normal",
                      get_json=None):
        captured.update(secid=secid, klt=klt, beg=beg, end=end, priority=priority)
        return pd.DataFrame({"datetime": pd.to_datetime(["2026-12-01 09:35"]),
                             "open": [1], "close": [1], "high": [1], "low": [1],
                             "volume": [1]})

    monkeypatch.setattr(eastmoney, "em_kline", fake_em_kline)
    eastmoney.minute_window("bond", "sz123001", 5, "20261201", "20261214",
                            priority="critical")
    assert captured == {
        "secid": "0.123001", "klt": "5", "beg": "20261201",
        "end": "20261214", "priority": "critical",
    }



def test_eastmoney_quote_adapter_keeps_beijing_market_mapping(monkeypatch):
    monkeypatch.setattr(
        eastmoney, "em_get_json",
        lambda *args, **kwargs: {"data": {"diff": [{
            "f12": "430047", "f13": 0, "f14": "北交所标的",
            "f2": "12.3", "f3": "0.5", "f5": "10",
            "f6": "12300", "f15": "12.4", "f16": "12.1",
            "f17": "12.2", "f18": "12.0",
        }]}},
    )
    result = eastmoney.quotes(["bj430047"])
    assert result["bj430047"]["price"] == 12.3



def test_eastmoney_provider_resolves_shared_http_client_and_guard_injections(monkeypatch):
    events = []

    class Response:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            return None

        def json(self):
            return {"rc": 0, "data": {"ok": True}}

    class Scheduler:
        def request(self, source, priority):
            events.append(("scheduled", source, priority))
            return nullcontext()

    def fake_http_get(url, params=None, headers=None, timeout=None):
        events.append(("http", url, params, timeout))
        return Response()

    monkeypatch.setattr(http_client, "http_get", fake_http_get)
    payload = eastmoney.em_get_json(
        "/provider-test", {"secid": "1.600000"},
        hosts=("push2his.eastmoney.com",), source="eastmoney-test",
        scheduler_instance=Scheduler(),
        before_request_fn=lambda source, priority: events.append(("before", source, priority)),
        after_request_fn=lambda source, error=None: events.append(
            ("after", source, type(error).__name__ if error else None)
        ),
    )

    assert payload == {"rc": 0, "data": {"ok": True}}
    assert events == [
        ("before", "eastmoney-test", "normal"),
        ("scheduled", "eastmoney-test", "normal"),
        ("http", "https://push2his.eastmoney.com/provider-test",
         {"secid": "1.600000"}, 15.0),
        ("after", "eastmoney-test", None),
    ]
