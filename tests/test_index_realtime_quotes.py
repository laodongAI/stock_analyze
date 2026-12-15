from __future__ import annotations

from application.services.index_realtime_quotes import IndexRealtimeQuoteService


class Cache:
    def __init__(self):
        self.calls = []

    def __call__(self, key, ttl, loader):
        self.calls.append((key, ttl))
        return loader()


class Logger:
    def __init__(self):
        self.messages = []

    def info(self, message, *args):
        self.messages.append((message, args))


def build_service(request_json, sina_quotes):
    cache = Cache()
    logger = Logger()
    service = IndexRealtimeQuoteService(
        request_json=request_json,
        hosts=("https://example.invalid",),
        request_token="test-token",
        sina_quotes=sina_quotes,
        cache=cache,
        logger=logger,
    )
    return service, cache, logger


def test_index_quotes_keep_eastmoney_payload_shape_and_cache_contract():
    calls = []

    def request_json(path, params, **kwargs):
        calls.append((path, params, kwargs))
        return {"data": {"diff": [
            {"f12": "000001", "f14": "上证指数", "f2": "3400.5", "f3": "0.25"},
            {"f12": "399006", "f14": "创业板指", "f2": "2100.2", "f3": "-0.5"},
        ]}}

    service, cache, logger = build_service(
        request_json, lambda symbols: (_ for _ in ()).throw(AssertionError("fallback called")),
    )
    assert service.fetch() == [
        {"code": "000001", "name": "上证指数", "price": 3400.5, "chg_pct": 0.25},
        {"code": "399006", "name": "创业板指", "price": 2100.2, "chg_pct": -0.5},
    ]
    assert cache.calls == [("indices_spot", 10)]
    assert calls[0][0] == "/api/qt/ulist.np/get"
    assert calls[0][1]["secids"] == "1.000001,0.399006"
    assert calls[0][2] == {"hosts": ("https://example.invalid",), "timeout": 10}
    assert logger.messages == []


def test_index_quotes_fall_back_to_sina_without_changing_result_shape():
    def request_json(*args, **kwargs):
        raise OSError("EastMoney unavailable")

    fallback_calls = []
    def sina_quotes(symbols):
        fallback_calls.append(symbols)
        return {
            "sh000001": {"name": "上证指数", "price": 3401.0, "chg_pct": 0.3},
            "sz399006": {"name": "创业板指", "price": 2101.0, "chg_pct": -0.2},
        }

    service, cache, logger = build_service(request_json, sina_quotes)
    assert service.fetch() == [
        {"code": "000001", "name": "上证指数", "price": 3401.0, "chg_pct": 0.3},
        {"code": "399006", "name": "创业板指", "price": 2101.0, "chg_pct": -0.2},
    ]
    assert fallback_calls == [["sh000001", "sz399006"]]
    assert cache.calls == [("indices_spot", 10)]
    assert logger.messages


def test_bonds_compatibility_facade_keeps_index_quote_return_shape(monkeypatch):
    from stock_analysis import bonds

    expected = [
        {"code": "000001", "name": "上证指数", "price": 3400.0, "chg_pct": 0.1},
    ]

    class Service:
        def fetch(self):
            return expected

    monkeypatch.setattr(bonds, "_get_index_realtime_quote_service", lambda: Service())
    assert bonds.fetch_indices_spot() is expected
