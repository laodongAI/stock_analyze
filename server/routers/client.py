# -*- coding: utf-8 -*-
"""全局客户端中心路由（自 client_api.py 平移）：/api/client/* 10 端点。"""
from fastapi import APIRouter, Body

from ..responses import err
from stock_analysis import em_client
from stock_analysis.log import get_logger

log = get_logger("api.client")

bp = APIRouter()


@bp.get("/api/client/status")
def status():
    """统一客户端状态（毫秒级窗口判定，不跑 OCR）。"""
    try:
        data = em_client.client_state()
        return data
    except Exception as exc:
        log.exception("读取客户端状态失败")
        return err(f"读取客户端状态失败：{exc}", 500)


@bp.post("/api/client/launch")
def launch(body: dict = Body(default={})):
    """启动客户端并等待行情界面就绪。"""
    try:
        return em_client.launch_client()
    except Exception as exc:
        log.exception("启动客户端失败")
        return err(f"启动客户端失败：{exc}", 500)


@bp.post("/api/client/open-trade")
def open_trade():
    """打开交易界面（面板或登录弹窗）；客户端未运行时自动先启动。"""
    try:
        if not em_client.find_main_hwnd() and not em_client.find_boot_splash():
            launched = em_client.launch_client()
            if not launched.get("ok"):
                return err(launched.get("msg", "客户端启动失败"))
        kind, hwnd = em_client.open_trade_ui()
        phase = em_client.client_state()["phase"]
        return {"ok": True, "kind": kind,
                "msg": "交易面板已打开" if kind == "pane" else "交易登录框已弹出，请登录",
                "phase": phase}
    except RuntimeError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("打开交易界面失败")
        return err(f"打开交易界面失败：{exc}", 500)


@bp.post("/api/client/login-trade")
def login_trade():
    """自动登录交易（受「允许自动登录」开关约束）。"""
    try:
        from stock_analysis import em_sync
        result = em_sync.auto_login()
        return {"ok": bool(result.get("ok")), "msg": result.get("msg", "")}
    except ValueError as exc:
        return err(exc)
    except RuntimeError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("自动登录失败")
        return err(f"自动登录失败：{exc}", 500)


@bp.post("/api/client/dismiss-popups")
def dismiss_popups():
    """清理客户端提示框/公告弹窗（ESC）。"""
    try:
        remaining = em_client.dismiss_notice_popups()
        return {"ok": not remaining,
                "msg": "提示框已清理" if not remaining
                       else f"有 {len(remaining)} 个弹窗 ESC 关不掉，请手动关闭",
                "remaining": [r[1][:16] for r in remaining]}
    except Exception as exc:
        return err(f"清理提示框失败：{exc}", 500)


@bp.post("/api/client/hotkey")
def hotkey(body: dict = Body(default={})):
    """发送键盘精灵快捷指令（白名单）。请求体: {keys: "23"}"""
    try:
        return em_client.send_hotkey(str(body.get("keys", "")))
    except Exception as exc:
        log.exception("快捷指令执行失败")
        return err(f"快捷指令执行失败：{exc}", 500)


@bp.post("/api/client/open-stock")
def open_stock(body: dict = Body(default={})):
    """在客户端打开指定证券（键盘精灵跳转）。请求体: {code: "123124"}"""
    try:
        return em_client.open_stock_in_client(str(body.get("code", "")))
    except Exception as exc:
        log.exception("客户端打开证券失败")
        return err(f"客户端打开证券失败：{exc}", 500)


@bp.post("/api/client/cancel-orders")
def cancel_orders():
    """打开撤单界面（指令22）。只打开界面，是否全撤由用户在客户端手动确认。"""
    try:
        return em_client.open_cancel_ui()
    except Exception as exc:
        log.exception("打开撤单界面失败")
        return err(f"打开撤单界面失败：{exc}", 500)


@bp.get("/api/client/hotkeys")
def hotkeys():
    """快捷指令白名单（供前端渲染指令按钮与说明）。"""
    return {"ok": True, "commands": em_client.HOTKEY_COMMANDS}


@bp.get("/api/client/cdp")
def cdp():
    """CEF(EMWeb) 远程调试探针（只读诊断，默认未开放）。"""
    try:
        from stock_analysis import em_cdp
        return em_cdp.probe()
    except Exception as exc:
        log.exception("CDP 探测失败")
        return err(f"CDP 探测失败：{exc}", 500)
