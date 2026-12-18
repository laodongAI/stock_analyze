from datetime import date

from backend.strategy_v2.domain.redemption_event_features import build_redemption_event_features


def test_redemption_event_calendar_countdowns_and_stage():
    event = {"event_status": "announced", "announced_date": "2026-12-01",
             "effective_date": "2026-12-21", "last_trade_date": "2026-12-18",
             "redemption_date": "2026-12-31"}
    result = build_redemption_event_features(event, date(2026, 12, 17))
    assert result["values"]["redeem_days_to_last_trade_calendar"] == 1
    assert result["values"]["redeem_days_to_redemption_calendar"] == 14
    assert result["stage"] == "announced"
    assert result["values"]["redeem_days_to_last_trade_trading"] is None


def test_redemption_trading_countdown_uses_injected_holiday_calendar():
    holiday = date(2026, 12, 18)
    result = build_redemption_event_features(
        {"event_status": "announced", "last_trade_date": "2026-12-22"},
        date(2026, 12, 17),
        is_trading_day=lambda day: day.weekday() < 5 and day != holiday,
    )
    assert result["values"]["redeem_days_to_last_trade_trading"] == 2
    assert result["validity"]["redeem_days_to_last_trade_trading"] is True


def test_redemption_event_stage_transitions():
    event = {"event_status": "announced", "announced_date": "2026-12-01",
             "effective_date": "2026-12-21", "last_trade_date": "2026-12-18",
             "redemption_date": "2026-12-31"}
    assert build_redemption_event_features(event, date(2026, 12, 22))["stage"] == "execution_window"
    assert build_redemption_event_features(event, date(2026, 12, 19))["stage"] == "last_trade_passed"
    assert build_redemption_event_features(event, date(2027, 1, 1))["stage"] == "completed"
    assert build_redemption_event_features(None, date(2026, 12, 17))["stage_valid"] is False


def test_cancelled_redemption_event_is_not_active():
    result = build_redemption_event_features(
        {"event_status": "已撤销"}, date(2026, 12, 17)
    )
    assert result["stage"] == "cancelled"
    assert result["stage_valid"] is True
