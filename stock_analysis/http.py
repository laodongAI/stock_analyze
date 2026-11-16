# -*- coding: utf-8 -*-
"""共享 HTTP 客户端（性能优化 2026-11-16）：requests.Session 连接池复用。

为什么：实测 /api/quad 冷 6.0s / 热 3.2s，而本地 SQLite 同数据读取仅 2.8ms——
瓶颈全在东财网络。旧代码每次 requests.get 新建 TCP+TLS 连接（握手 300~700ms/次，
且本机网络对东财 TLS 频繁重置），四图一次要打 6~8 个请求，握手开销占大头。
Session + HTTPAdapter 连接池让同主机后续请求复用已建连接（keep-alive）。

用法：
    from .http import http_get_json
    j = http_get_json("https://host/path", params=..., timeout=...)

重试策略不变（调用方各自的 retry/multi-host 逻辑）；本模块只管连接复用。
"""
import threading

import requests
from requests.adapters import HTTPAdapter

from .log import get_logger

log = get_logger("http")

# 连接池：每主机保持的连接数（四图并行 4 worker × 各自多请求，16 足够）
_POOL_SIZE = 16
_session: requests.Session | None = None
_lock = threading.Lock()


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
    """带连接复用的 GET（语义同 requests.get，调用方处理 raise_for_status/json）。"""
    return _get_session().get(url, params=params, headers=headers, timeout=timeout)


def http_get_json(url: str, params: dict | None = None, headers: dict | None = None,
                  timeout: float = 15.0) -> dict:
    """带连接复用的 GET 并解析 JSON（失败抛原异常，由调用方重试/换镜像）。"""
    r = http_get(url, params=params, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()
