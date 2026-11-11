# -*- coding: utf-8 -*-
"""东方财富持仓同步 HTTP API（Blueprint，由 app.py 注册）。

接口一览（统一前缀 /api/em）：
    GET  /status             客户端/交易面板状态 + 凭据打码信息 + 最近同步记录
    GET  /detect             主动跑一次 OCR 判断登录状态（较慢）
    POST /credentials        保存资金账号与交易密码（密码 DPAPI 加密落库）
    POST /login              用已保存凭据自动登录交易
    POST /sync               同步数据，body.target = all|account|positions|orders|deals
    POST /cancel-orders      撤销全部在途委托（全撤A+是(Y)+双重读回验证）
    GET  /positions          本地持仓（含现价重算盈亏）
    GET  /account            最近一次资金快照
    GET  /orders             当日委托
    GET  /deals              当日成交
    GET  /sync-log           同步日志
    GET  /snapshot/<name>    查看同步时保存的面板截图

说明：只读客户端数据，不提供任何下单接口。
"""
import os
import re

from flask import Blueprint, jsonify, request, send_file

from . import em_client, em_sync
from .log import get_logger

# 蓝图：统一挂在 /api/em 下
bp = Blueprint("em", __name__, url_prefix="/api/em")
# 模块日志器
log = get_logger("em_api")

# 截图文件名字白名单：只允许同步模块生成的“时间戳.png”
_SNAPSHOT_RE = re.compile(r"^\d{8}_\d{6}_\d{3}\.png$")


from .http import error_response as _err


@bp.get("/status")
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
        return jsonify(data)
    except Exception as exc:
        log.exception("读取客户端状态失败")
        return _err(f"读取客户端状态失败：{exc}", 500)


@bp.post("/autologin")
def autologin_toggle():
    """开启/关闭自动登录总开关。请求体: {enabled: true|false}"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify({"ok": True, **em_sync.set_auto_login(bool(body.get("enabled")))})
    except Exception as exc:
        log.exception("设置自动登录开关失败")
        return _err(f"设置失败：{exc}", 500)


@bp.get("/detect")
def detect():
    """主动识别交易面板状态（会截屏并跑 OCR，约数秒）。"""
    try:
        state = em_client.detect_state(ttl=0)
        return jsonify({"ok": True, "state": state})
    except Exception as exc:
        log.exception("识别交易面板状态失败")
        return _err(f"识别交易面板状态失败：{exc}", 500)


@bp.post("/credentials")
def credentials():
    """保存资金账号与交易密码。

    请求体:
        {account: "<资金账号>", password: "<交易密码>", remember: true}
        password 可以不传，表示只更新账号。
    """
    body = request.get_json(silent=True) or {}
    try:
        info = em_sync.set_credentials(str(body.get("account", "")),
                                       str(body.get("password", "") or ""),
                                       bool(body.get("remember", True)))
        return jsonify(info)
    except ValueError as exc:
        return _err(exc)
    except Exception as exc:
        log.exception("保存交易凭据失败")
        return _err(f"保存交易凭据失败：{exc}", 500)


@bp.delete("/credentials")
def credentials_delete():
    """清除已保存的资金账号与交易密码密文（D10），并关闭自动登录。"""
    try:
        return jsonify(em_sync.clear_credentials())
    except Exception as exc:
        log.exception("清除凭据失败")
        return _err(f"清除凭据失败：{exc}", 500)


@bp.post("/login")
def login():
    """使用已保存的凭据自动登录交易（行情登录由客户端自动完成）。"""
    try:
        result = em_sync.auto_login()
        return jsonify({"ok": bool(result.get("ok")), "msg": result.get("msg", "")})
    except ValueError as exc:
        return _err(exc)
    except RuntimeError as exc:
        return _err(exc)
    except Exception as exc:
        log.exception("自动登录失败")
        return _err(f"自动登录失败：{exc}", 500)


@bp.get("/pending-orders")
def pending_orders_api():
    """在途委托 + 冻结估算（含挂单时长 age_minutes，A2.7）。"""
    try:
        return jsonify({"ok": True, **em_sync.pending_orders()})
    except Exception as exc:
        log.exception("读取在途委托失败")
        return _err(f"读取在途委托失败：{exc}", 500)


@bp.post("/cancel-orders")
def cancel_orders():
    """撤销全部在途委托（A2.7）。

    走实测链路：撤单页 → 全撤A → 是(Y) → 双重读回验证；每步 fail-closed，
    任何一步读不到预期立即停止并交人工。请求体可传 {scope:"all"}（当前仅全撤）。
    """
    try:
        return jsonify(em_sync.cancel_all_orders())
    except RuntimeError as exc:
        return _err(exc)
    except Exception as exc:
        log.exception("撤销在途委托失败")
        return _err(f"撤销在途委托失败：{exc}", 500)


@bp.post("/sync")
def sync():
    """同步数据。

    请求体:
        {target: "all" | "account" | "positions" | "orders" | "deals"}
    """
    body = request.get_json(silent=True) or {}
    target = str(body.get("target", "all")).strip()
    try:
        if target == "all":
            return jsonify(em_sync.sync_all())
        funcs = {"account": em_sync.sync_account, "positions": em_sync.sync_positions,
                 "orders": em_sync.sync_orders, "deals": em_sync.sync_deals}
        if target not in funcs:
            return _err(f"不支持的同步目标：{target}")
        return jsonify(funcs[target]())
    except ValueError as exc:
        return _err(exc)
    except RuntimeError as exc:
        return _err(exc)
    except Exception as exc:
        log.exception("同步 %s 失败", target)
        return _err(f"同步失败：{exc}", 500)


@bp.get("/positions")
def positions():
    """本地持仓列表。"""
    try:
        return jsonify(em_sync.list_positions())
    except Exception as exc:
        return _err(f"读取持仓失败：{exc}", 500)


@bp.get("/account")
def account():
    """最近一次资金快照。"""
    try:
        return jsonify({"ok": True, "account": em_sync.latest_account()})
    except Exception as exc:
        return _err(f"读取资金信息失败：{exc}", 500)


@bp.get("/orders")
def orders():
    """当日委托列表。"""
    try:
        return jsonify(em_sync.list_orders(int(request.args.get("limit", 100))))
    except Exception as exc:
        return _err(f"读取委托失败：{exc}", 500)


@bp.get("/deals")
def deals():
    """当日成交列表。"""
    try:
        return jsonify(em_sync.list_deals(int(request.args.get("limit", 100))))
    except Exception as exc:
        return _err(f"读取成交失败：{exc}", 500)


@bp.get("/sync-log")
def sync_log():
    """同步日志（最新在前）。"""
    try:
        return jsonify(em_sync.list_sync_log(int(request.args.get("limit", 50))))
    except Exception as exc:
        return _err(f"读取同步日志失败：{exc}", 500)


@bp.get("/snapshot/<name>")
def snapshot(name: str):
    """返回同步时保存的面板截图（仅允许白名单文件名，防目录穿越）。"""
    if not _SNAPSHOT_RE.match(name):
        return _err("非法的截图文件名")
    path = os.path.join(em_sync.SNAPSHOT_DIR, name)
    if not os.path.isfile(path):
        return _err("截图不存在", 404)
    return send_file(path, mimetype="image/png")
