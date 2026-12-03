from stock_analysis import fusion_paper_engine


def test_scan_fails_closed_when_growth_index_is_green(monkeypatch):
    monkeypatch.setattr(
        fusion_paper_engine,
        "growth_index_market_gate",
        lambda **kwargs: {
            "available": True,
            "buy_environment": False,
            "risk_off": True,
            "reason": "创业板指数15分钟MACD处于绿区",
        },
    )
    result = fusion_paper_engine.scan_approved_signals_once()
    assert result["orders_created"] == 0
    assert result["signals"] == 0
    assert result["market_regime"] == "growth_index_risk_off"
    assert "绿区" in result["reason"]


def test_scan_fails_closed_when_growth_index_data_is_missing(monkeypatch):
    monkeypatch.setattr(
        fusion_paper_engine,
        "growth_index_market_gate",
                        lambda **kwargs: {
            "available": False,
            "buy_environment": False,
            "risk_off": False,
            "reason": "创业板指数行情缺失",
        },
    )
    result = fusion_paper_engine.scan_approved_signals_once()
    assert result["orders_created"] == 0
    assert result["signals"] == 0
    assert result["market_regime"] == "growth_index_unconfirmed"
