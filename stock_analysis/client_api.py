# -*- coding: utf-8 -*-
"""全局客户端中心 HTTP API（交易下单 / 持仓同步 共用）。

接口（前缀 /api/client，全部需要入口 cookie 鉴权）：
    GET  /status        统一状态机（closed/booting/quote_ready/trade_login/trade_ready + 提示框数）
    POST /launch        启动客户端并等待行情就绪（幂等）
    POST /open-trade    打开交易界面（清理提示框 + F12 + 重试，处理启动闪屏）
    POST /login-trade   自动登录交易（需先开启「允许自动登录」开关）
    POST /dismiss-popups 仅清理提示框/公告弹窗（ESC）

设计原则：客户端是全局单例资源，状态唯一、入口唯一；
两个功能页不再各自维护"连接客户端"逻辑。
"""
import threading

from flask import Blueprint, jsonify, request

from . import em_client, em_sync
from .log import get_logger

bp = Blueprint("client", __name__, url_prefix="/api/client")
log = get_logger("client_api")

# GUI 动作全局串行：launch/open-trade/login 任何时刻只允许一个在执行
_action_lock = threading.Lock()
# 正在执行的长时间动作（供状态接口返回，前端显示"进行中"）
_busy = {"action": None}


from .http import error_response as _err


@bp.get("/status")
def status():
    """统一客户端状态（毫秒级窗口判定，不跑 OCR）。"""
    try:
        data = em_client.client_state()
        data.update(em_sync.auto_login_info())
        data["busy"] = _busy["action"]
        data["ok"] = True
        return jsonify(data)
    except Exception as exc:
        log.exception("读取客户端状态失败")
        return _err(f"读取客户端状态失败：{exc}", 500)


@bp.post("/launch")
def launch():
    """启动客户端并等待行情界面就绪。"""
    if _busy["action"]:
        return _err(f"正在执行「{_busy['action']}」，请稍候")
    with _action_lock:
        _busy["action"] = "启动客户端"
        try:
            return jsonify(em_client.launch_client())
        except Exception as exc:
            log.exception("启动客户端失败")
            return _err(f"启动客户端失败：{exc}", 500)
        finally:
            _busy["action"] = None


@bp.post("/open-trade")
def open_trade():
    """打开交易界面（面板或登录弹窗）；客户端未运行时自动先启动，会清理提示框并自动重试 F12。"""
    if _busy["action"]:
        return _err(f"正在执行「{_busy['action']}」，请稍候")
    with _action_lock:
        _busy["action"] = "打开交易界面"
        try:
            if not em_client.find_main_hwnd() and not em_client.find_boot_splash():
                launched = em_client.launch_client()   # 易用性：用户跳过步骤1也能直达
                if not launched.get("ok"):
                    return _err(launched.get("msg", "客户端启动失败"))
            # 审计 C12：改用公开的 gui_session（带占用提示与超时），
            # 不再直接引用 em_client 的私有锁
            with em_client.gui_session("打开交易界面"):
                kind, hwnd = em_client.open_trade_ui()
            phase = em_client.client_state()["phase"]
            return jsonify({"ok": True, "kind": kind,
                            "msg": "交易面板已打开" if kind == "pane" else "交易登录框已弹出，请登录",
                            "phase": phase})
        except RuntimeError as exc:
            return _err(str(exc))
        except Exception as exc:
            log.exception("打开交易界面失败")
            return _err(f"打开交易界面失败：{exc}", 500)
        finally:
            _busy["action"] = None


@bp.post("/login-trade")
def login_trade():
    """自动登录交易（受「允许自动登录」开关约束；验证窗口出现会中止提示人工）。"""
    if _busy["action"]:
        return _err(f"正在执行「{_busy['action']}」，请稍候")
    with _action_lock:
        _busy["action"] = "自动登录交易"
        try:
            result = em_sync.auto_login()
            return jsonify({"ok": bool(result.get("ok")), "msg": result.get("msg", "")})
        except ValueError as exc:
            return _err(str(exc))
        except RuntimeError as exc:
            return _err(str(exc))
        except Exception as exc:
            log.exception("自动登录失败")
            return _err(f"自动登录失败：{exc}", 500)
        finally:
            _busy["action"] = None


@bp.post("/dismiss-popups")
def dismiss_popups():
    """清理客户端提示框/公告弹窗（ESC）。"""
    try:
        remaining = em_client.dismiss_notice_popups()
        return jsonify({"ok": not remaining,
                        "msg": "提示框已清理" if not remaining
                               else f"有 {len(remaining)} 个弹窗 ESC 关不掉，请手动关闭",
                        "remaining": [r[1][:16] for r in remaining]})
    except Exception as exc:
        return _err(f"清理提示框失败：{exc}", 500)


@bp.post("/hotkey")
def hotkey():
    """发送键盘精灵快捷指令（白名单）。

    请求体: {keys: "23"}。允许值见 em_client.HOTKEY_COMMANDS
    （21闪买/23闪卖/22撤单/61,63,65,66,67排名/301-303板块/0,1）。
    """
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(em_client.send_hotkey(str(body.get("keys", ""))))
    except Exception as exc:
        log.exception("快捷指令执行失败")
        return _err(f"快捷指令执行失败：{exc}", 500)


@bp.post("/open-stock")
def open_stock():
    """在客户端打开指定证券（键盘精灵跳转）。请求体: {code: "123124"}"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(em_client.open_stock_in_client(str(body.get("code", ""))))
    except Exception as exc:
        log.exception("客户端打开证券失败")
        return _err(f"客户端打开证券失败：{exc}", 500)


@bp.post("/cancel-orders")
def cancel_orders():
    """打开撤单界面（指令22）。只打开界面，是否全撤由用户在客户端手动确认。"""
    try:
        return jsonify(em_client.open_cancel_ui())
    except Exception as exc:
        log.exception("打开撤单界面失败")
        return _err(f"打开撤单界面失败：{exc}", 500)


@bp.get("/hotkeys")
def hotkeys():
    """快捷指令白名单（供前端渲染指令按钮与说明）。"""
    return jsonify({"ok": True, "commands": em_client.HOTKEY_COMMANDS})


@bp.get("/cdp")
def cdp():
    """CEF(EMWeb) 远程调试探针（只读诊断）。

    当前客户端版本交易面板是自绘而非 CEF，CDP 读不到持仓；本端点仅用于
    客户端升级后验证「交易页是否迁到 CEF」（迁移后可评估 CDP 直读 DOM）。
    端口默认未开放：需以 SA_CLIENT_CDP_PORT=<端口> 环境变量启动服务端并
    重启客户端才可用，见 stock_analysis/em_cdp.py 模块说明。
    """
    try:
        from . import em_cdp

        return jsonify(em_cdp.probe())
    except Exception as exc:
        log.exception("CDP 探测失败")
        return _err(f"CDP 探测失败：{exc}", 500)
