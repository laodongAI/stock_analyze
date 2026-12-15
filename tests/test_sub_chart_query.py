import pytest

from application.services.sub_chart_query import SubChartQueryService


def _service():
    calls = []
    def stock(code, period, limit):
        calls.append(("stock", code, period, limit))
        return [1, 2], True
    def index(code, period, limit):
        calls.append(("index", code, period, limit))
        return [3], False
    service = SubChartQueryService(
        stock_page=stock, index_page=index,
        chart_payload=lambda frame, **kwargs: {"timestamps": ["2026-12-15T09:30:00"]},
        max_bars_by_period={"15": 500}, supported_periods=("5", "15"),
    )
    return service, calls


def test_sub_chart_query_selects_correct_market_provider_and_cursor():
    service, calls = _service()
    stock = service.query("stock", "000001", "15")
    sh = service.query("sh", "", "5")
    cyb = service.query("cyb", "", "15")
    assert stock["has_more"] is True
    assert stock["next_before"] == "2026-12-15T09:30:00"
    assert calls[0] == ("stock", "000001", "15", 500)
    assert calls[1] == ("index", "000001", "5", 800)
    assert calls[2] == ("index", "399006", "15", 500)


def test_sub_chart_query_rejects_invalid_kind_period_and_missing_stock_code():
    service, _ = _service()
    with pytest.raises(ValueError, match="不支持的 kind"):
        service.query("unknown", "", "15")
    with pytest.raises(ValueError, match="不支持的周期"):
        service.query("sh", "", "60")
    with pytest.raises(ValueError, match="正股需要 code"):
        service.query("stock", "", "15")
