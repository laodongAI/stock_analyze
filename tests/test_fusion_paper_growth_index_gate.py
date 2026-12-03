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


def test_quote_age_does_not_accumulate_during_lunch_break(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_day", lambda day: True)
    bar_end = datetime(2026, 12, 3, 11, 30, tzinfo=tz)
    lunch_check = datetime(2026, 12, 3, 12, 23, tzinfo=tz)
    assert fusion_paper_engine._trading_elapsed_minutes(bar_end, lunch_check) == 0


def test_quote_age_accumulates_during_open_session_only(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_day", lambda day: True)
    bar_end = datetime(2026, 12, 3, 13, 0, tzinfo=tz)
    active_check = datetime(2026, 12, 3, 13, 42, tzinfo=tz)
    assert fusion_paper_engine._trading_elapsed_minutes(bar_end, active_check) == 42


def test_quote_age_does_not_accumulate_overnight(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_day", lambda day: True)
    previous_close = datetime(2026, 12, 3, 15, 0, tzinfo=tz)
    next_open = datetime(2026, 12, 4, 9, 30, tzinfo=tz)
    assert fusion_paper_engine._trading_elapsed_minutes(previous_close, next_open) == 0
