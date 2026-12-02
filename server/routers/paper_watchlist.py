# -*- coding: utf-8 -*-
"""实盘模拟10只可转债监控池API。"""
from fastapi import APIRouter, Body

from ..responses import err
from stock_analysis import paper_watchlist
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.paper_watchlist")


@bp.get("/api/strategy/fusion/paper/watchlist")
def get_paper_watchlist():
    try:
        return paper_watchlist.list_watchlist()
    except Exception:
        log.exception("模拟监控池查询失败")
        return err("模拟监控池查询失败，详情见服务端日志", 500)


@bp.put("/api/strategy/fusion/paper/watchlist")
def put_paper_watchlist(body: dict = Body(...)):
    try:
        codes = body.get("codes")
        if not isinstance(codes, list):
            return err("codes必须是数组")
        return paper_watchlist.replace_watchlist(codes)
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("模拟监控池保存失败")
        return err("模拟监控池保存失败，详情见服务端日志", 500)
