# -*- coding: utf-8 -*-
"""东方财富持仓同步路由（自 em_api.py 平移）：/api/em/* 15 端点。只读客户端数据。"""
import os
import re

from fastapi import APIRouter, Body, Query
from fastapi.responses import FileResponse

from server.responses import err
from stock_analysis import em_client, em_sync
from stock_analysis.log import get_logger

log = get_logger("api.em")

bp = APIRouter()

# 截图文件名字白名单：只允许同步模块生成的"时间戳.png"
_SNAPSHOT_RE = re.compile(r"^\d{8}_\d{6}_\d{3}\.png$")


@bp.get("/api/em/status")
def status():
    """客户端状态 + 已配置账号（打码）+ 最近一次同步记录 + 自动登录开关。"""
    try:
        data = em_sync.client_status()
        data.update({
            "ok": True,
            "credential": em_sync.credential_info(),
            "last_sync": (em_sync.list_sync_log(1) or [None])[0],
            "snapshot": em_sync.latest_snapshot(),
            **em_sync.auto_login_info(),
        })
        return data
    except Exception as exc:
        log.exception("读取客户端状态失败")
        return err(f"读取客户端状态失败：{exc}", 500)


@bp.post("/api/em/autologin")
def autologin_toggle(body: dict = Body(default={})):
    """开启/关闭自动登录总开关。请求体: {enabled: true|false}"""
    try:
        return {"ok": True, **em_sync.set_auto_login(bool(body.get("enabled")))}
    except Exception as exc:
        log.exception("设置自动登录开关失败")
        return err(f"设置失败：{exc}", 500)


@bp.get("/api/em/auto-sync")
def position_auto_sync_status():
    """需求3：持仓/资金自动同步状态（开关、周期、线程存活、最近一轮结果）。"""
    try:
        return em_sync.auto_sync_status()
    except Exception as exc:
        log.exception("读取持仓自动同步状态失败")
        return err(f"读取失败：{exc}", 500)


@bp.post("/api/em/auto-sync")
def position_auto_sync_set(body: dict = Body(default={})):
    """需求3：更新持仓自动同步配置。请求体: {enabled?: bool, seconds?: int(≥10)}"""
    try:
        enabled = body.get("enabled")
        seconds = body.get("seconds")
        return em_sync.set_position_auto_sync(
            None if enabled is None else bool(enabled),
            None if seconds is None else int(seconds))
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("设置持仓自动同步失败")
        return err(f"设置失败：{exc}", 500)


@bp.get("/api/em/detect")
def detect():
    """主动识别交易面板状态（会截屏并跑 OCR，约数秒）。"""
    try:
        state = em_client.detect_state(ttl=0)
        return {"ok": True, "state": state}
    except Exception as exc:
        log.exception("识别交易面板状态失败")
        return err(f"识别交易面板状态失败：{exc}", 500)


@bp.post("/api/em/credentials")
def credentials(body: dict = Body(default={})):
    """保存资金账号与交易密码（密码 DPAPI 加密落库）。"""
    try:
        return em_sync.set_credentials(str(body.get("account", "")),
                                       str(body.get("password", "") or ""),
                                       bool(body.get("remember", True)))
    except ValueError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("保存交易凭据失败")
        return err(f"保存交易凭据失败：{exc}", 500)


@bp.delete("/api/em/credentials")
def credentials_delete():
    """清除已保存的资金账号与交易密码密文（D10），并关闭自动登录。"""
    try:
        return em_sync.clear_credentials()
    except Exception as exc:
        log.exception("清除凭据失败")
        return err(f"清除凭据失败：{exc}", 500)


@bp.post("/api/em/login")
def login():
    """使用已保存的凭据自动登录交易（行情登录由客户端自动完成）。"""
    try:
        result = em_sync.auto_login()
        return {"ok": bool(result.get("ok")), "msg": result.get("msg", "")}
    except ValueError as exc:
        return err(exc)
    except RuntimeError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("自动登录失败")
        return err(f"自动登录失败：{exc}", 500)


@bp.get("/api/em/pending-orders")
def pending_orders_api():
    """在途委托 + 冻结估算（含挂单时长 age_minutes，A2.7）。"""
    try:
        return {"ok": True, **em_sync.pending_orders()}
    except Exception as exc:
        log.exception("读取在途委托失败")
        return err(f"读取在途委托失败：{exc}", 500)


@bp.post("/api/em/cancel-orders")
def cancel_orders():
    """撤销全部在途委托（A2.7）：全撤A → 是(Y) → 双重读回验证，fail-closed。"""
    try:
        return em_sync.cancel_all_orders()
    except RuntimeError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("撤销在途委托失败")
        return err(f"撤销在途委托失败：{exc}", 500)


@bp.post("/api/em/sync")
def sync(body: dict = Body(default={})):
    """同步数据。请求体: {target: "all" | "account" | "positions" | "orders" | "deals"}"""
    target = str(body.get("target", "all")).strip()
    try:
        if target == "all":
            return em_sync.sync_all()
        funcs = {"account": em_sync.sync_account, "positions": em_sync.sync_positions,
                 "orders": em_sync.sync_orders, "deals": em_sync.sync_deals}
        if target not in funcs:
            return err(f"不支持的同步目标：{target}")
        return funcs[target]()
    except ValueError as exc:
        return err(exc)
    except RuntimeError as exc:
        return err(exc)
    except Exception as exc:
        log.exception("同步 %s 失败", target)
        return err(f"同步失败：{exc}", 500)


@bp.get("/api/em/positions")
def positions():
    try:
        return em_sync.list_positions()
    except Exception as exc:
        return err(f"读取持仓失败：{exc}", 500)


@bp.get("/api/em/account")
def account():
    try:
        return {"ok": True, "account": em_sync.latest_account()}
    except Exception as exc:
        return err(f"读取资金信息失败：{exc}", 500)


@bp.get("/api/em/orders")
def orders(limit: int = Query(default=100)):
    try:
        return em_sync.list_orders(limit)
    except Exception as exc:
        return err(f"读取委托失败：{exc}", 500)


@bp.get("/api/em/deals")
def deals(limit: int = Query(default=100)):
    try:
        return em_sync.list_deals(limit)
    except Exception as exc:
        return err(f"读取成交失败：{exc}", 500)


@bp.get("/api/em/sync-log")
def sync_log(limit: int = Query(default=50)):
    try:
        return em_sync.list_sync_log(limit)
    except Exception as exc:
        return err(f"读取同步日志失败：{exc}", 500)


@bp.get("/api/em/snapshot/{name}")
def snapshot(name: str):
    """返回同步时保存的面板截图（仅允许白名单文件名，防目录穿越）。"""
    if not _SNAPSHOT_RE.match(name):
        return err("非法的截图文件名")
    path = os.path.join(em_sync.SNAPSHOT_DIR, name)
    if not os.path.isfile(path):
        return err("截图不存在", 404)
    return FileResponse(path, media_type="image/png")
