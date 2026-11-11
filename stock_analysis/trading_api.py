"""交易相关 HTTP API（Blueprint，由 app.py 注册）。"""
from flask import Blueprint, jsonify, request

from .http import error_response as _err
from .log import get_logger
from .trading import manager

log = get_logger("trading_api")

bp = Blueprint("trade", __name__, url_prefix="/api/trade")


@bp.get("/status")
def status():
    return jsonify(manager.status())


@bp.post("/connect")
def connect():
    try:
        return jsonify(manager.client.connect())
    except Exception as e:
        log.exception("交易客户端连接失败")
        return _err(e, 500)


@bp.post("/mode")
def set_mode():
    req = request.get_json()
    mode = req.get("mode")
    if mode == "live" and req.get("confirm") is not True:
        return _err("开启实盘需显式确认（confirm=true）")
    try:
        manager.set_mode(mode)
        return jsonify({"ok": True, "mode": str(manager.mode)})
    except ValueError as e:
        return _err(e)


@bp.post("/estimate")
def estimate():
    """下单前估算（D3/A3.3）：现价/折算张数/金额/费用/滑点阈值，供确认弹窗展示。"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify({"ok": True, **manager.estimate(
            str(body.get("side", "buy")),
            str(body.get("code", "")).strip(),
            str(body.get("ratio", "1/4")),
            int(body["num"]) if body.get("num") else None,
            float(body["price"]) if body.get("price") not in (None, "") else None)})
    except ValueError as e:
        return _err(e)
    except Exception as e:
        log.exception("估算失败 side=%s code=%s", body.get("side"), body.get("code"))
        return _err(f"估算失败：{e}", 500)


@bp.post("/order")
def order():
    req = request.get_json()
    if manager.mode == "live" and req.get("confirm") is not True:
        return _err("实盘下单需显式确认（confirm=true）")
    try:
        return jsonify(manager.place_order(
            req.get("side"), str(req.get("code", "")).strip(),
            str(req.get("ratio", "1/4")),
            expect_price=(float(req["price"]) if req.get("price") not in (None, "") else None)))
    except ValueError as e:
        log.warning("下单被拒绝：%s %s %s -> %s", req.get("side"), req.get("code"), req.get("ratio"), e)
        return _err(e)
    except Exception as e:
        log.exception("下单执行异常 side=%s code=%s ratio=%s mode=%s",
                      req.get("side"), req.get("code"), req.get("ratio"), manager.mode)
        return _err(f"下单失败：{e}", 500)


@bp.get("/positions")
def positions():
    return jsonify(manager.list_positions())


@bp.post("/positions")
def add_position():
    req = request.get_json()
    try:
        manager.add_position(str(req.get("code", "")).strip(),
                             float(req.get("cost", 0)), int(req.get("num", 0)))
        return jsonify({"ok": True})
    except (ValueError, TypeError) as e:
        return _err(e)


@bp.delete("/positions/<code>")
def del_position(code):
    manager.delete_position(code)
    return jsonify({"ok": True})


@bp.post("/positions/import-em")
def import_em_positions():
    """从「持仓同步」页最近一次客户端同步导入持仓（止损监控用）。"""
    try:
        return jsonify(manager.import_em_positions())
    except ValueError as e:
        return _err(e)


@bp.get("/orders")
def orders():
    return jsonify(manager.list_orders())


@bp.post("/stoploss")
def stoploss():
    req = request.get_json()
    try:
        manager.set_stoploss(bool(req.get("enabled")), float(req.get("pct", 2)))
        return jsonify({"ok": True})
    except (ValueError, TypeError) as e:
        return _err(e)
