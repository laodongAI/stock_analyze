# -*- coding: utf-8 -*-
"""东方财富客户端 CEF(EMWeb) 远程调试探针（opt-in，默认关闭）。

2026-11-09 实测结论（完整证据见 docs/东方财富客户端集成设计.md 第 18 节）：
  - 客户端不剥离未知启动参数：``mainfree.exe --remote-debugging-port=9222``
    启动后端口真实监听（绑定 127.0.0.1），CDP HTTP/WebSocket 均可用；
  - 但当前版本交易面板（#32770 → CElementFrameWnd_DC → ContainerWnd_DC）是
    纯自绘、不经 CEF 渲染；CEF 只承载一个隐藏的 ``PreCreatedWebBrowser``
    空壳页（Preload/index.html，无业务内容），打开交易面板/排名页 CDP 目标
    数始终为 1 —— **CDP 目前读不到持仓/委托/行情数据**；
  - 本模块只保留探测能力：若未来客户端把交易页迁到 CEF（行业趋势），
    用 ``GET /api/client/cdp`` 即可立刻验证并评估 CDP 直读 DOM 的可行性。

安全注意：
  - 打开的调试端口允许本机任意进程驱动 CEF 页面，属于额外攻击面；
  - 因此默认不开启：仅设置环境变量 ``SA_CLIENT_CDP_PORT=<端口>`` 时，
    :func:`stock_analysis.em_client.launch_client` 才会带该参数启动客户端。
"""
import os

# 调试端口的环境变量名（不进数据库：避免误开启，保持纯诊断定位）
CDP_PORT_ENV = "SA_CLIENT_CDP_PORT"
# 未显式配置时的探测端口（仅 probe 用，不影响启动参数）
DEFAULT_PORT = 9222
# HTTP 探测超时（秒）：诊断接口不该挂住调用方
PROBE_TIMEOUT = 2.0


def configured_port() -> int | None:
    """读取环境变量里配置的 CDP 调试端口。

    返回:
        端口号 int；未配置或值非法时返回 None（即不开启）。
    """
    raw = os.environ.get(CDP_PORT_ENV, "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def launch_args() -> list:
    """启动客户端时应附加的 CEF 参数。

    返回:
        如 ``["--remote-debugging-port=9222"]``；未配置端口时为 ``[]``。
    """
    port = configured_port()
    return [f"--remote-debugging-port={port}"] if port else []


def probe(port: int | None = None, timeout: float = PROBE_TIMEOUT) -> dict:
    """探测客户端 CDP 调试端口并列出可调试目标（只读，不建立 WebSocket 会话）。

    参数:
        port: 端口；不传时依次取环境变量配置值、默认 9222。
        timeout: HTTP 超时秒数。
    返回:
        {ok, port, reachable, targets: [{type, title, url}], msg}。
    """
    import requests

    port = port or configured_port() or DEFAULT_PORT
    out = {"ok": False, "port": port, "reachable": False, "targets": [], "msg": ""}
    try:
        resp = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=timeout)
        resp.raise_for_status()
        targets = resp.json()
    except Exception as exc:
        out["msg"] = (f"调试端口 {port} 未开放：客户端未带该参数启动（默认行为）"
                      f"或客户端未运行。详情：{exc}")
        return out
    out["reachable"] = True
    out["targets"] = [{"type": t.get("type"), "title": (t.get("title") or "")[:80],
                       "url": (t.get("url") or "")[:200]} for t in targets]
    out["ok"] = True
    out["msg"] = f"CDP 可用，{len(targets)} 个可调试目标"
    return out
