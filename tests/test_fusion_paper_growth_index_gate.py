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


def test_gate_rejects_previous_day_index_state_during_current_session(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pandas as pd

    tz = ZoneInfo("Asia/Shanghai")
    old_bar = pd.DataFrame({
        "datetime": [pd.Timestamp("2026-12-02 14:45:00")],
        "close": [100.0], "volume": [1000.0],
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_kline",
                        lambda code, period: old_bar.copy())
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_day", lambda day: True)
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_time", lambda now=None: True)
    monkeypatch.setattr(
        "stock_analysis.paper_market_regime.evaluate_growth_index_regime",
        lambda fifteen, five: {
            "available": True, "buy_environment": True, "risk_off": False,
            "index_15m": {"datetime": str(fifteen.iloc[-1]["datetime"])},
        },
    )
    result = fusion_paper_engine.growth_index_market_gate(
        now=datetime(2026, 12, 3, 10, 0, tzinfo=tz))
    assert result["available"] is False
    assert result["buy_environment"] is False
    assert "当日15分钟行情" in result["reason"]


def test_gate_keeps_morning_index_data_available_during_lunch(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pandas as pd

    tz = ZoneInfo("Asia/Shanghai")
    morning_bar = pd.DataFrame({
        "datetime": [pd.Timestamp("2026-12-03 11:15:00")],
        "close": [100.0], "volume": [1000.0],
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_kline",
                        lambda code, period: morning_bar.copy())
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_day", lambda day: True)
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_time", lambda now=None: False)
    monkeypatch.setattr(
        "stock_analysis.paper_market_regime.evaluate_growth_index_regime",
        lambda fifteen, five: {
            "available": True, "buy_environment": True, "risk_off": False,
            "index_15m": {"datetime": str(fifteen.iloc[-1]["datetime"])},
        },
    )
    result = fusion_paper_engine.growth_index_market_gate(
        now=datetime(2026, 12, 3, 12, 23, tzinfo=tz))
    assert result["available"] is True
    assert result["buy_environment"] is True
    assert result["index_15m"]["age_minutes"] == 0
