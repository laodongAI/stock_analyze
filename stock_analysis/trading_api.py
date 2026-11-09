"""交易相关 HTTP API（Blueprint，由 app.py 注册）。"""
from flask import Blueprint, jsonify, request

from .trading import manager

bp = Blueprint("trade", __name__, url_prefix="/api/trade")


def _err(e, code=400):
    return jsonify({"error": str(e)}), code


@bp.get("/status")
def status():
    return jsonify(manager.status())


@bp.post("/connect")
def connect():
    try:
        return jsonify(manager.client.connect())
    except Exception as e:
        return _err(e, 500)


@bp.post("/mode")
def set_mode():
    req = request.get_json()
    mode = req.get("mode")
    if mode == "live" and req.get("confirm") is not True:
        return _err("开启实盘需显式确认（confirm=true）")
    try:
        manager.set_mode(mode)
        return jsonify({"ok": True, "mode": manager.mode})
    except ValueError as e:
        return _err(e)


@bp.post("/order")
def order():
    req = request.get_json()
    if manager.mode == "live" and req.get("confirm") is not True:
        return _err("实盘下单需显式确认（confirm=true）")
    try:
        return jsonify(manager.place_order(req.get("side"), str(req.get("code", "")).strip(),
                                           str(req.get("ratio", "1/4"))))
    except ValueError as e:
        return _err(e)
    except Exception as e:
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