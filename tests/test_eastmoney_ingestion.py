import threading

import pytest

from stock_analysis import data, eastmoney_scheduler, source_guard, http


class Response:
    def __init__(self, payload=None, status_code=200, headers=None):
        self.payload = {} if payload is None else payload
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


def _mock_guard(monkeypatch):
    events = []
    monkeypatch.setattr(data, "before_request", lambda source, priority: events.append(("before", source)))
    monkeypatch.setattr(data, "after_request",
                        lambda source, exc=None: events.append(("after", source, type(exc).__name__ if exc else None)))
    monkeypatch.setattr(data, "block_source",
                        lambda source, seconds, reason: events.append(("block", source, seconds, reason)))
    return events


def test_eastmoney_429_stops_mirror_fallback_and_honors_retry_after(monkeypatch):
    events = _mock_guard(monkeypatch)
    calls = []
    monkeypatch.setattr("stock_analysis.http.http_get", lambda *a, **k: (
        calls.append(a[0]) if "/__test__/" in a[0] else None) or
        Response(status_code=429, headers={"Retry-After": "120"}))
    with pytest.raises(data.EastmoneyResponseError, match="HTTP 429"):
        data.em_get_json("/__test__/eastmoney-429", {}, hosts=("push2his.eastmoney.com",
                                                               "1.push2his.eastmoney.com"),
                         source="test_eastmoney_429")
    assert calls == ["https://push2his.eastmoney.com/__test__/eastmoney-429"]
    assert any(item[0] == "block" and item[1] == "test_eastmoney_429" and item[2] == 120.0 for item in events)


def test_eastmoney_business_rc_error_is_not_reported_as_success(monkeypatch):
    events = _mock_guard(monkeypatch)
    calls = []
    monkeypatch.setattr("stock_analysis.http.http_get", lambda *a, **k: (
        calls.append(a[0]) if "/__test__/" in a[0] else None) or
        Response({"rc": 100, "rt": 1, "data": None}))
    with pytest.raises(data.EastmoneyResponseError, match="rc=100"):
        data.em_get_json("/__test__/eastmoney-rc", {}, hosts=("push2his.eastmoney.com",
                                                               "1.push2his.eastmoney.com"), source="test_eastmoney_rc")
    assert len(calls) == 1
    assert ("after", "test_eastmoney_rc", "EastmoneyResponseError") in events
    assert not any(item[0] == "block" and item[1] == "test_eastmoney_rc" for item in events)


def test_eastmoney_success_requires_json_object(monkeypatch):
    events = _mock_guard(monkeypatch)
    monkeypatch.setattr("stock_analysis.http.http_get", lambda *a, **k: Response(["not", "object"]))
    with pytest.raises(data.EastmoneyResponseError, match="JSON对象"):
        data.em_get_json("/__test__/eastmoney-json", {}, hosts=("push2his.eastmoney.com",), source="test_eastmoney_json")
    assert ("after", "test_eastmoney_json", "EastmoneyResponseError") in events


def test_scheduler_limits_concurrent_requests():
    scheduler = eastmoney_scheduler.EastmoneyRequestScheduler(max_concurrency=2, min_interval=0)
    entered = 0
    peak = 0
    lock = threading.Lock()
    release = threading.Event()

    def worker():
        nonlocal entered, peak
        with scheduler.request(source_guard.EAST_HIS):
            with lock:
                entered += 1
                peak = max(peak, entered)
            release.wait(1)
            with lock:
                entered -= 1

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    # 让并发请求进入调度器后检查峰值，再统一释放。
    import time
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        with lock:
            if peak >= 2:
                break
        time.sleep(0.01)
    with lock:
        assert peak == 2
    release.set()
    for thread in threads:
        thread.join(2)
    assert all(not thread.is_alive() for thread in threads)



def test_http_diagnostics_redact_credentials():
    assert "secret" not in http._fmt_headers({"Authorization": "secret"})
    assert "***REDACTED***" in http._fmt_headers({"Authorization": "secret"})
    url = http._redact_url("https://example.test/path?token=abc&secid=1.123456")
    assert "abc" not in url and "secid=1.123456" in url



def test_scheduler_prioritizes_critical_over_bulk_waiters():
    scheduler = eastmoney_scheduler.EastmoneyRequestScheduler(max_concurrency=1, min_interval=0)
    entered = []
    first_inside = threading.Event()
    release_first = threading.Event()

    def first():
        with scheduler.request(source_guard.EAST_HIS, "normal"):
            entered.append("first")
            first_inside.set()
            release_first.wait(5)

    def bulk():
        with scheduler.request(source_guard.EAST_HIS, "bulk"):
            entered.append("bulk")

    def critical():
        with scheduler.request(source_guard.EAST_HIS, "critical"):
            entered.append("critical")

    t_first = threading.Thread(target=first)
    t_first.start()
    assert first_inside.wait(1)
    t_bulk = threading.Thread(target=bulk)
    t_bulk.start()
    import time
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with scheduler._condition:
            if scheduler._waiting["bulk"]:
                break
        time.sleep(0.001)
    with scheduler._condition:
        assert scheduler._waiting["bulk"] == 1
    t_critical = threading.Thread(target=critical)
    t_critical.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with scheduler._condition:
            if scheduler._waiting["critical"]:
                break
        time.sleep(0.001)
    with scheduler._condition:
        assert scheduler._waiting["critical"] == 1
    release_first.set()
    for thread in (t_first, t_critical, t_bulk):
        thread.join(2)
    assert entered == ["first", "critical", "bulk"]
    assert all(not thread.is_alive() for thread in (t_first, t_critical, t_bulk))



def test_eastmoney_rejects_non_object_data_payload(monkeypatch):
    events = _mock_guard(monkeypatch)
    monkeypatch.setattr("stock_analysis.http.http_get",
                        lambda *a, **k: Response({"rc": 0, "data": []}))
    with pytest.raises(data.EastmoneyResponseError, match="data字段结构异常"):
        data.em_get_json("/__test__/eastmoney-data", {}, source="test_eastmoney_data")
    assert ("after", "test_eastmoney_data", "EastmoneyResponseError") in events



def test_eastmoney_host_groups_select_distinct_breakers():
    assert data._eastmoney_source_for_hosts(data.EM_LIST_HOSTS) == data.EAST_LIST
    assert data._eastmoney_source_for_hosts(data.EM_HIS_HOSTS) == data.EAST_HIS
    assert data._eastmoney_source_for_hosts(("custom-mirror.example",)) == data.EAST_HIS
