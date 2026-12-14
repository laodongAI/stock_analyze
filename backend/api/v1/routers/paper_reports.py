# -*- coding: utf-8 -*-
"""实盘模拟每日收益报告API。"""
from fastapi import APIRouter, Query

from server.responses import err
from stock_analysis import paper_reports
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.paper_reports")


@bp.get("/api/strategy/fusion/paper/reports/daily")
def get_daily_paper_report(report_date: str | None = Query(default=None)):
    try:
        return paper_reports.get_daily_report(report_date)
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("每日模拟收益报告查询失败")
        return err("每日模拟收益报告查询失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/paper/reports/daily/generate")
def generate_daily_paper_report(body: dict | None = None):
    body = body or {}
    try:
        return paper_reports.generate_daily_report(
            body.get("report_date"), body.get("capital_base"))
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("每日模拟收益报告生成失败")
        return err("每日模拟收益报告生成失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/reports/history")
def list_daily_paper_reports(limit: int = Query(default=30, ge=1, le=180)):
    try:
        return paper_reports.list_daily_reports(limit)
    except Exception:
        log.exception("每日模拟收益报告历史查询失败")
        return err("每日模拟收益报告历史查询失败，详情见服务端日志", 500)
