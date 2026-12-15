from threading import Lock

from application.services.trading_calendar_loader import TradingCalendarLoader


class Logger:
    def __init__(self):
        self.messages = []

    def info(self, *args):
        self.messages.append(("info", args))

    def warning(self, *args):
        self.messages.append(("warning", args))


def test_loader_publishes_holidays_once_and_preserves_loaded_state():
    calls = []
    state = {"loaded": False, "holidays": set()}
    logger = Logger()
    loader = TradingCalendarLoader(
        provider=type("Provider", (), {
            "fetch_trade_dates": lambda self: calls.append("fetch") or {"2026-12-14"},
        })(),
        build_holiday_dates=lambda dates: {"2026-12-15"} if dates else set(),
        logger=logger,
    )
    refresh = lambda: loader.refresh(
        is_loaded=lambda: state["loaded"],
        lock=Lock(),
        set_loaded=lambda days: state.update(loaded=True, holidays=days),
    )
    assert refresh() is True
    assert refresh() is True
    assert calls == ["fetch"]
    assert state == {"loaded": True, "holidays": {"2026-12-15"}}


def test_loader_failure_does_not_mark_calendar_loaded():
    logger = Logger()
    state = {"loaded": False, "holidays": set()}
    loader = TradingCalendarLoader(
        provider=type("Provider", (), {
            "fetch_trade_dates": lambda self: (_ for _ in ()).throw(RuntimeError("offline")),
        })(),
        build_holiday_dates=lambda dates: set(),
        logger=logger,
    )
    assert loader.refresh(
        is_loaded=lambda: state["loaded"],
        lock=Lock(),
        set_loaded=lambda days: state.update(loaded=True, holidays=days),
    ) is False
    assert state["loaded"] is False
    assert logger.messages[-1][0] == "warning"
