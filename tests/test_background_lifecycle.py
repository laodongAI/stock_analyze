from stock_analysis import alerts
from stock_analysis import store, t0
from stock_analysis.trading import manager


def test_terms_and_selfopt_threads_stop_and_restart(monkeypatch):
    import contextlib
    from stock_analysis import selfopt, terms

    class Result:
        def fetchone(self):
            return (1,)

    class Connection:
        def execute(self, *args):
            return Result()

    monkeypatch.setattr(terms, "_db", lambda: contextlib.nullcontext(Connection()))
    monkeypatch.setattr(selfopt, "_db", lambda: contextlib.nullcontext(Connection()))
    monkeypatch.setattr(terms.store, "fetched_today", lambda key: True)
    assert terms.start_sync_thread() is True
    assert terms.start_sync_thread() is False
    assert terms.stop_sync_thread(timeout=2) is True
    assert terms.start_sync_thread() is True
    assert terms.stop_sync_thread(timeout=2) is True
    assert selfopt.start_review_thread() is True
    assert selfopt.start_review_thread() is False
    assert selfopt.stop_review_thread(timeout=2) is True
    assert selfopt.start_review_thread() is True
    assert selfopt.stop_review_thread(timeout=2) is True


def test_t0_alert_and_trade_monitors_stop_and_restart(monkeypatch):
    monkeypatch.setattr(store, "is_trading_time", lambda: False)
    assert t0.start_monitor(lambda *args, **kwargs: None) is True
    assert t0.start_monitor(lambda *args, **kwargs: None) is False
    assert t0.stop_monitor(timeout=2) is True
    assert t0.start_monitor(lambda *args, **kwargs: None) is True
    assert t0.stop_monitor(timeout=2) is True

    monkeypatch.setattr(alerts, "is_trading_time", lambda: False)
    alerts.engine._restored = True
    assert alerts.engine.start() is True
    assert alerts.engine.start() is False
    assert alerts.engine.stop(timeout=2) is True
    assert alerts.engine.start() is True
    assert alerts.engine.stop(timeout=2) is True

    monkeypatch.setattr(manager, "_ensure_config", lambda: None)
    assert manager.start_monitor(lambda *args, **kwargs: None) is True
    assert manager.start_monitor(lambda *args, **kwargs: None) is False
    assert manager.stop_monitor(timeout=2) is True
    assert manager.start_monitor(lambda *args, **kwargs: None) is True
    assert manager.stop_monitor(timeout=2) is True
