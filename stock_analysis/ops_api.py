# -*- coding: utf-8 -*-
"""系统运维 HTTP API（Blueprint，由 app.py 注册）。

所有接口仅本机使用（Flask 绑定 127.0.0.1），不提供任何“执行任意命令”的入口。
"""
from flask import Blueprint, jsonify, request

from . import docstore, ops
from .http import error_response as _err
from .log import get_logger

log = get_logger("ops_api")

# 蓝图：统一挂在 /api/ops 下
bp = Blueprint("ops", __name__, url_prefix="/api/ops")


@bp.get("/overview")
def overview():
    """运维总览：应用信息、缓存状态、归档库状态、三个服务状态。"""
    try:
        return jsonify(ops.overview())
    except Exception as exc:
        log.exception("读取运维总览失败")
        return _err(f"读取运维状态失败：{exc}", 500)


@bp.get("/status")
def status():
    """查询全部服务状态（轻量接口，供前端定时轮询）。"""
    try:
        return jsonify({"ok": True, "services": [ops.status(name) for name in ops.SERVICES]})
    except Exception as exc:
        log.exception("读取服务状态失败")
        return _err(f"读取服务状态失败：{exc}", 500)


@bp.post("/service/<name>/start")
def service_start(name: str):
    """启动指定服务（仅 redis / mongodb）。"""
    try:
        return jsonify(ops.start(name))
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        log.exception("启动服务 %s 失败", name)
        return _err(f"启动服务失败：{exc}", 500)


@bp.post("/service/<name>/stop")
def service_stop(name: str):
    """停止指定服务（仅 redis / mongodb）。"""
    try:
        return jsonify(ops.stop(name))
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        log.exception("停止服务 %s 失败", name)
        return _err(f"停止服务失败：{exc}", 500)


@bp.post("/service/<name>/restart")
def service_restart(name: str):
    """重启指定服务（仅 redis / mongodb）。"""
    try:
        return jsonify(ops.restart(name))
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        log.exception("重启服务 %s 失败", name)
        return _err(f"重启服务失败：{exc}", 500)


@bp.get("/logs/<name>")
def logs(name: str):
    """查看服务日志尾部内容。

    查询参数:
        lines: 返回行数，默认 80，最大 200。
    """
    try:
        lines = request.args.get("lines", 80)
        return jsonify({"ok": True, **ops.tail_log(name, int(lines))})
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        log.exception("读取日志 %s 失败", name)
        return _err(f"读取日志失败：{exc}", 500)


@bp.get("/alerts")
def alerts():
    """读取 MongoDB 中的预警历史。

    查询参数:
        limit: 返回条数，默认 100。
        code: 可选，按转债代码过滤。
    """
    try:
        limit = int(request.args.get("limit", 100))
        code = request.args.get("code") or None
        rows = docstore.recent_alerts(limit, code)
        return jsonify({"ok": True, "available": docstore.available(), "items": rows})
    except Exception as exc:
        log.exception("读取预警历史失败")
        return _err(f"读取预警历史失败：{exc}", 500)
