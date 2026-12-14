# -*- coding: utf-8 -*-
"""自动模拟操盘手法和独立策略账户API。"""
from fastapi import APIRouter, Body

from server.responses import err
from stock_analysis import paper_methods
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.paper_methods")


@bp.get("/api/strategy/fusion/paper/methods")
def get_paper_methods():
    try:
        return paper_methods.list_methods()
    except Exception:
        log.exception("模拟操盘手法查询失败")
        return err("模拟操盘手法查询失败，详情见服务端日志", 500)


@bp.put("/api/strategy/fusion/paper/methods")
def put_paper_methods(body: dict = Body(...)):
    try:
        methods = body.get("methods")
        if not isinstance(methods, list):
            return err("methods必须是数组")
        return paper_methods.save_methods(methods)
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("模拟操盘手法保存失败")
        return err("模拟操盘手法保存失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/accounts")
def get_paper_accounts():
    try:
        return paper_methods.list_accounts()
    except Exception:
        log.exception("独立模拟账户查询失败")
        return err("独立模拟账户查询失败，详情见服务端日志", 500)
