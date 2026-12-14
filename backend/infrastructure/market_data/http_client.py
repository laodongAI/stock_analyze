# -*- coding: utf-8 -*-
"""共享 HTTP 客户端（性能优化 2026-11-16）：requests.Session 连接池复用。

为什么：实测 /api/quad 冷 6.0s / 热 3.2s，而本地 SQLite 同数据读取仅 2.8ms——
瓶颈全在东财网络。旧代码每次 requests.get 新建 TCP+TLS 连接（握手 300~700ms/次，
且本机网络对东财 TLS 频繁重置），四图一次要打 6~8 个请求，握手开销占大头。
Session + HTTPAdapter 连接池让同主机后续请求复用已建连接（keep-alive）。

请求/响应诊断日志（默认关闭，可通过环境变量或运维 API 开关）：
  - 开启后打印最终请求 URL（含 query）、请求参数/请求头；
  - 打印响应状态码、耗时、响应头和响应体；
  - 响应体按 SA_HTTP_LOG_BODY_LIMIT（默认 512KB）截断；设为 0 表示不截断。
  - 敏感请求头、认证参数始终脱敏；日志开关不改变业务请求行为。

用法：
    from infrastructure.market_data.http_client import http_get_json
    j = http_get_json("https://host/path", params=..., timeout=...)

重试策略不变（调用方各自的 retry/multi-host 逻辑）；本模块只管连接复用。
"""
import os
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from requests.adapters import HTTPAdapter

from infrastructure.observability.logging import get_logger

log = get_logger("http")

# 连接池：每主机保持的连接数（四图并行 4 worker × 各自多请求，16 足够）
_POOL_SIZE = 16
_session: requests.Session | None = None
# 保护 Session 初始化与日志开关读取的线程锁
_lock = threading.Lock()

# ---- 同源串行化（需求1，2026-12-01）----
# 用户要求：同一个获取地址（host）同时只允许一个请求线程，不同地址并行
# （例如一个线程读新浪、一个线程读东方财富）。目的：避免同源并发触发
# 东财 push2 等数据源的限流熔断（实测多 worker 并发拉同一 host 是熔断主因）。
_host_locks: dict[str, threading.Lock] = {}      # host → 串行锁
_host_locks_guard = threading.Lock()              # 保护锁字典本身


def _host_lock(url: str) -> threading.Lock:
    """取 url 所属 host 的串行锁（懒创建，双检锁保证每 host 仅一把）。

    参数:
        url: 完整请求地址。
    返回:
        该 host 专属的 threading.Lock。
    """
    host = (urlsplit(url).netloc or url).lower()
    lock = _host_locks.get(host)
    if lock is None:
        with _host_locks_guard:
            lock = _host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                _host_locks[host] = lock
    return lock


def host_serialization_status() -> dict:
    """同源串行化诊断：已登记的 host 数量（供运维页展示，不含敏感信息）。"""
    with _host_locks_guard:
        return {"hosts": sorted(_host_locks.keys())}

def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

# 详细请求/响应日志默认关闭，避免高频行情把磁盘日志打满。
_LOG_ENABLED = _env_bool("SA_HTTP_LOG_ENABLED", False)
# 响应体日志截断上限（字节）：0=不截断；默认 512KB。
_BODY_LIMIT = max(0, int(os.environ.get("SA_HTTP_LOG_BODY_LIMIT", "524288")))


def http_logging_status() -> dict:
    """返回 HTTP 请求/响应诊断日志配置。"""
    with _lock:
        return {"enabled": _LOG_ENABLED, "body_limit_bytes": _BODY_LIMIT,
                "body_limit_unlimited": _BODY_LIMIT == 0}


def set_http_logging_enabled(enabled: bool) -> dict:
    """运行时开关 HTTP 请求/响应诊断日志；仅影响后续请求。"""
    if not isinstance(enabled, bool):
        raise TypeError("enabled 必须是布尔值")
    global _LOG_ENABLED
    with _lock:
        _LOG_ENABLED = enabled
        result = {"enabled": _LOG_ENABLED, "body_limit_bytes": _BODY_LIMIT,
                  "body_limit_unlimited": _BODY_LIMIT == 0}
    log.warning("HTTP 请求/响应详细日志已%s", "开启" if enabled else "关闭")
    return result


def _logging_enabled() -> bool:
    with _lock:
        return _LOG_ENABLED


_SECRET_KEYS = {"authorization", "proxy-authorization", "cookie", "set-cookie",
                "x-api-key", "api_key", "apikey", "access_token", "token",
                "password", "passwd", "secret", "signature", "sign"}


def _redact_mapping(values) -> dict:
    """日志保留诊断字段，但不输出认证/密钥类参数。"""
    safe = {}
    for key, value in (values or {}).items():
        safe[key] = "***REDACTED***" if str(key).lower() in _SECRET_KEYS else value
    return safe


def _redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        query = [(key, "***REDACTED***" if key.lower() in _SECRET_KEYS else value)
                 for key, value in parse_qsl(parts.query, keep_blank_values=True)]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    except Exception:
        return url


def _fmt_headers(headers) -> str:
    """请求/响应头转单行字符串，敏感头字段脱敏。"""
    safe = _redact_mapping(headers)
    return ", ".join(f"{k}={v}" for k, v in safe.items()) or "-"


def _log_request(method: str, url: str, params, headers, timeout: float):
    """打印一条抓取请求的完整信息（INFO 级）。

    参数:
        method: HTTP 方法。
        url: 请求 URL。
        params: 查询参数字典。
        headers: 请求头字典。
        timeout: 超时秒数。"""
    if not _logging_enabled():
        return
    # 使用 requests 的 URL 编码规则构造最终 URL，避免只打印基础 URL 而漏掉 query。
    try:
        final_url = requests.Request(method.upper(), url, params=params).prepare().url or url
    except Exception:
        final_url = url
    log.info("[抓取请求] %s %s | params=%s | headers={%s} | timeout=%ss",
             method.upper(), _redact_url(final_url),
             _redact_mapping(params) if params else "-", _fmt_headers(headers), timeout)


def _log_response(r: requests.Response, elapsed_ms: float, body_text: str):
    """打印一条抓取响应的完整信息（INFO 级，响应体超限截断）。

    参数:
        r: requests 响应对象。
        elapsed_ms: 请求耗时（毫秒）。
        body_text: 响应体文本（已安全解码）。"""
    if not _logging_enabled():
        return
    size = len(body_text.encode("utf-8", errors="ignore"))
    if _BODY_LIMIT and size > _BODY_LIMIT:
        shown = body_text[:_BODY_LIMIT] + f"...(截断，全文 {size} 字节)"
    else:
        shown = body_text
    log.info("[抓取响应] %s %s | %d | %.0fms | headers={%s} | body(%d字节)=%s",
             r.request.method.upper(), _redact_url(r.url), r.status_code, elapsed_ms,
             _fmt_headers(dict(r.headers)), size, shown)


def _safe_text(r: requests.Response) -> str:
    """响应体文本（编码探测失败时按字节强制解码，绝不因日志抛异常）。"""
    try:
        return r.text
    except Exception:
        return r.content.decode("utf-8", errors="replace")


def _get_session() -> requests.Session:
    """进程级单例 Session（懒加载，线程安全）。"""
    global _session
    if _session is None:
        with _lock:
            if _session is None:
                s = requests.Session()
                adapter = HTTPAdapter(pool_connections=8, pool_maxsize=_POOL_SIZE)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                _session = s
                log.info("共享 HTTP Session 已创建（连接池 maxsize=%d）", _POOL_SIZE)
    return _session


def http_get(url: str, params: dict | None = None, headers: dict | None = None,
             timeout: float = 15.0) -> requests.Response:
    """带连接复用的 GET（语义同 requests.get，调用方处理 raise_for_status/json）。

    每次请求/响应都完整打印日志（用户要求 2026-11-27）：
    URL+params+headers → 状态码+耗时+响应头+响应体。"""
    if _logging_enabled():
        _log_request("GET", url, params, headers, timeout)
    start = time.time()
    try:
        # 需求1：同一 host 串行发出（不同 host 互不阻塞），避免同源并发限流
        with _host_lock(url):
            r = _get_session().get(url, params=params, headers=headers, timeout=timeout)
    except Exception as exc:
        # 请求异常也要完整记录（网络重置/超时是排查重点）
        if _logging_enabled():
            log.error("[抓取失败] GET %s | params=%s | 耗时 %.0fms | 异常: %s",
                      _redact_url(url), _redact_mapping(params) if params else "-",
                      (time.time() - start) * 1000, exc)
        raise
    if _logging_enabled():
        _log_response(r, (time.time() - start) * 1000, _safe_text(r))
    return r


def http_get_json(url: str, params: dict | None = None, headers: dict | None = None,
                  timeout: float = 15.0) -> dict:
    """带连接复用的 GET 并解析 JSON（失败抛原异常，由调用方重试/换镜像）。"""
    r = http_get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()
