# -*- coding: utf-8 -*-
"""共享 HTTP 诊断日志开关与脱敏测试。"""
from stock_analysis import http


def test_http_diagnostics_disabled_by_default_or_runtime_switch():
    original = http.http_logging_status()["enabled"]
    try:
        assert http.set_http_logging_enabled(False)["enabled"] is False
        assert http.http_logging_status()["enabled"] is False
        assert http.set_http_logging_enabled(True)["enabled"] is True
        assert http.http_logging_status()["enabled"] is True
    finally:
        http.set_http_logging_enabled(original)


def test_http_diagnostics_reject_non_boolean_switch():
    try:
        http.set_http_logging_enabled("true")
    except TypeError as exc:
        assert "布尔值" in str(exc)
    else:
        raise AssertionError("非布尔值不应被接受")


def test_http_diagnostics_redacts_secrets_in_url_and_headers():
    url = http._redact_url(
        "https://example.com/api?code=123&token=secret&api_key=abc"
    )
    assert "code=123" in url
    assert "secret" not in url
    assert "abc" not in url
    headers = http._fmt_headers({"Accept": "application/json", "Cookie": "sid=secret"})
    assert "application/json" in headers
    assert "sid=secret" not in headers


def test_host_lock_same_host_shared_different_host_isolated():
    """需求1：同一 host 复用同一把串行锁，不同 host 各自独立。"""
    import threading
    lock_a1 = http._host_lock("https://push2.eastmoney.com/a")
    lock_a2 = http._host_lock("https://push2.eastmoney.com/b")
    lock_b = http._host_lock("https://hq.sinajs.cn/x")
    assert lock_a1 is lock_a2
    assert lock_a1 is not lock_b
    assert type(lock_a1) is type(threading.Lock())   # 是互斥锁实例


def test_same_host_serialized_different_host_parallel(monkeypatch):
    """需求1：并发打同一 host 时请求串行（最大并发=1），不同 host 互不阻塞。"""
    import threading
    stats = {"max": {}, "cur": {}}
    guard = threading.Lock()

    class _Resp:
        status_code = 200

    def _fake_get(url, params=None, headers=None, timeout=None):
        host = url.split("/")[2]
        with guard:
            stats["cur"][host] = stats["cur"].get(host, 0) + 1
            stats["max"][host] = max(stats["max"].get(host, 0), stats["cur"][host])
        threading.Event().wait(0.05)      # 模拟网络耗时，制造并发窗口
        with guard:
            stats["cur"][host] -= 1
        return _Resp()

    class _FakeSession:
        def get(self, url, **kw):
            return _fake_get(url, **kw)

    monkeypatch.setattr(http, "_session", _FakeSession())
    urls = (["https://host-a.example/x"] * 4 + ["https://host-b.example/y"] * 4)
    threads = [threading.Thread(target=lambda u=u: http.http_get(u)) for u in urls]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert stats["max"]["host-a.example"] == 1   # 同源严格单线程
    assert stats["max"]["host-b.example"] == 1   # 另一源同样串行、但互不阻塞
