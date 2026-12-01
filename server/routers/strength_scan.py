# -*- coding: utf-8 -*-
"""开盘强势扫描 API。"""
from fastapi import APIRouter, Query

from ..responses import err
from stock_analysis import strength_scan

bp = APIRouter()


@bp.get("/api/strength-scan/readiness")
def strength_scan_readiness():
    """本地数据覆盖率预检；只读数据库，不触发网络抓取。"""
    try:
        return {"ok": True, **strength_scan.data_readiness()}
    except Exception:
        return err("读取强势扫描数据覆盖率失败，详情见服务端日志", 500)


@bp.get("/api/strength-scan")
def strength_scan_run(top_n: int = Query(default=10, ge=1, le=30),
                      as_of: str | None = Query(default=None)):
    """生成开盘强势观察池。as_of 仅用于历史复盘，格式 YYYY-MM-DD。"""
    try:
        return {"ok": True, **strength_scan.scan_local_strength(top_n=top_n, as_of=as_of)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        return err("强势扫描失败，详情见服务端日志", 500)
