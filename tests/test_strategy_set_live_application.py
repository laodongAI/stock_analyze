import pytest

from application.services.strategy_set_live_engine import RuleSetLiveEngine


class _Market:
    pass


class _Ledger:
    pass


class _Calendar:
    def is_trading_time(self, value=None):
        return True


def test_live_engine_requires_explicit_composition_ports():
    with pytest.raises(ValueError, match="requires market, ledger and calendar"):
        RuleSetLiveEngine()


def test_live_engine_status_uses_injected_calendar_port():
    engine = RuleSetLiveEngine(
        market=_Market(), ledger=_Ledger(), calendar=_Calendar(),
    )
    status = engine.status()
    assert status["paper_only"] is True
    assert status["market_open"] is True
    assert status["sessions"] == []
