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
