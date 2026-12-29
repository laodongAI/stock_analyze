# -*- coding: utf-8 -*-
"""交易路由（自 trading_api.py 平移）：/api/trade/* 11 端点。"""
from fastapi import APIRouter, Body

from api.responses import err
from stock_analysis.log import get_logger
from stock_analysis.trading import manager

log = get_logger("api.trade")

bp = APIRouter()


@bp.get("/api/trade/status")
def status():
    return manager.status()


@bp.post("/api/trade/connect")
def connect():
    try:
        return manager.client.connect()
    except Exception as e:
        log.exception("交易客户端连接失败")
        return err(e, 500)


@bp.post("/api/trade/mode")
def set_mode(body: dict = Body(...)):
    mode = body.get("mode")
    if mode == "live" and body.get("confirm") is not True:
        return err("开启实盘需显式确认（confirm=true）")
    try:
        manager.set_mode(mode)
        return {"ok": True, "mode": str(manager.mode)}
    except (ValueError, PermissionError) as e:
        return err(e)


@bp.post("/api/trade/estimate")
def estimate(body: dict = Body(default={})):
    """下单前估算（D3/A3.3）：现价/折算张数/金额/费用/滑点阈值，供确认弹窗展示。"""
    try:
        return {"ok": True, **manager.estimate(
            str(body.get("side", "buy")),
            str(body.get("code", "")).strip(),
            str(body.get("ratio", "1/4")),
            int(body["num"]) if body.get("num") else None,
            float(body["price"]) if body.get("price") not in (None, "") else None)}
    except ValueError as e:
        return err(e)
    except Exception as e:
        log.exception("估算失败 side=%s code=%s", body.get("side"), body.get("code"))
        return err(f"估算失败：{e}", 500)


@bp.post("/api/trade/order")
def order(body: dict = Body(...)):
    if manager.mode == "live" and body.get("confirm") is not True:
        return err("实盘下单需显式确认（confirm=true）")
    try:
        return manager.place_order(
            body.get("side"), str(body.get("code", "")).strip(),
            str(body.get("ratio", "1/4")),
            expect_price=(float(body["price"]) if body.get("price") not in (None, "") else None))
    except ValueError as e:
        log.warning("下单被拒绝：%s %s %s -> %s", body.get("side"), body.get("code"),
                    body.get("ratio"), e)
        return err(e)
    except Exception as e:
        log.exception("下单执行异常 side=%s code=%s ratio=%s mode=%s",
                      body.get("side"), body.get("code"), body.get("ratio"), manager.mode)
        return err(f"下单失败：{e}", 500)


@bp.get("/api/trade/positions")
def positions():
    return manager.list_positions()


@bp.post("/api/trade/positions")
def add_position(body: dict = Body(...)):
    try:
        manager.add_position(str(body.get("code", "")).strip(),
                             float(body.get("cost", 0)), int(body.get("num", 0)))
        return {"ok": True}
    except (ValueError, TypeError) as e:
        return err(e)


@bp.delete("/api/trade/positions/{code}")
def del_position(code: str, mode: str | None = None):
    if mode not in (None, "live", "paper"):
        return err("mode 只能是 live 或 paper")
    manager.delete_position(code, mode)
    return {"ok": True}


@bp.post("/api/trade/positions/import-em")
def import_em_positions():
    """从「持仓同步」页最近一次客户端同步导入持仓（止损监控用）。"""
    try:
        return manager.import_em_positions()
    except ValueError as e:
        return err(e)


@bp.get("/api/trade/orders")
def orders():
    return manager.list_orders()


@bp.get("/api/trade/orders/{order_id}/audit")
def order_audit(order_id: int):
    try:
        return manager.list_order_audit(order_id)
    except Exception as e:
        log.exception("读取委托审计失败 order_id=%s", order_id)
        return err(f"读取委托审计失败：{e}", 500)


@bp.post("/api/trade/orders/{order_id}/resolve")
def resolve_order(order_id: int, body: dict = Body(...)):
    """人工核实状态不确定的实盘委托；不会自动向客户端补发或重试订单。"""
    if body.get("confirm") is not True:
        return err("人工核实必须显式确认（confirm=true）")
    try:
        return manager.resolve_unverified_order(
            order_id, str(body.get("resolution", "")), str(body.get("reason", "")))
    except ValueError as e:
        return err(e)


@bp.post("/api/trade/stoploss")
def stoploss(body: dict = Body(...)):
    try:
        manager.set_stoploss(bool(body.get("enabled")), float(body.get("pct", 2)))
        return {"ok": True}
    except (ValueError, TypeError) as e:
        return err(e)
