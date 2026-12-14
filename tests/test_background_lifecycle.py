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
    alert_engine = alerts.AlertEngine()
    alert_engine._restored = True
    assert alert_engine.start() is True
    assert alert_engine.start() is False
    assert alert_engine.stop(timeout=2) is True
    assert alert_engine.start() is True
    assert alert_engine.stop(timeout=2) is True

    manager_instance = type(manager)()
    monkeypatch.setattr(manager_instance, "_ensure_config", lambda: None)
    assert manager_instance.start_monitor(lambda *args, **kwargs: None) is True
    assert manager_instance.start_monitor(lambda *args, **kwargs: None) is False
    assert manager_instance.stop_monitor(timeout=2) is True
    assert manager_instance.start_monitor(lambda *args, **kwargs: None) is True
    assert manager_instance.stop_monitor(timeout=2) is True


def test_cb_events_thread_stops_and_restarts(monkeypatch):
    from stock_analysis import cb_events

    monkeypatch.setattr(cb_events.store, "is_trading_day", lambda day: False)
    assert cb_events.start_sync_thread() is True
    assert cb_events.start_sync_thread() is False
    assert cb_events.stop_sync_thread(timeout=2) is True
    assert cb_events.start_sync_thread() is True
    assert cb_events.stop_sync_thread(timeout=2) is True


def test_ops_supervisor_stops_and_restarts(monkeypatch):
    import threading
    from stock_analysis import ops

    entered = threading.Event()
    monkeypatch.setattr(ops, "AUTO_START_ENABLED", True)
    monkeypatch.setattr(ops, "ensure_services", lambda: entered.set())
    assert ops.start_supervisor(interval=60) is True
    assert ops.start_supervisor(interval=60) is False
    assert entered.wait(2)
    assert ops.stop_supervisor(timeout=2) is True
    assert ops.autostart_state()["supervisor_running"] is False
    assert ops.start_supervisor(interval=60) is True
    assert ops.stop_supervisor(timeout=2) is True
