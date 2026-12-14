# -*- coding: utf-8 -*-
"""开盘强势扫描 API 与可复盘实验记录。"""
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from server.responses import err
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
    """生成开盘强势观察池，并自动保存完整审计记录。"""
    try:
        return {"ok": True, **strength_scan.scan_local_strength(top_n=top_n, as_of=as_of)}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        try:
            failed_run_id = strength_scan.record_scan_failure(top_n, as_of, repr(exc))
        except Exception:
            failed_run_id = None
        return {"ok": False, "error": "强势扫描失败，详情见服务端日志",
                "run_id": failed_run_id}


@bp.get("/api/strength-scan/runs")
def strength_scan_runs(limit: int = Query(default=30, ge=1, le=100)):
    """历史扫描实验记录列表。"""
    try:
        return {"ok": True, "items": strength_scan.list_scan_runs(limit)}
    except Exception:
        return err("读取扫描历史失败，详情见服务端日志", 500)


@bp.get("/api/strength-scan/runs/{run_id}")
def strength_scan_run_detail(run_id: str, include_source: bool = False):
    """读取一次实验的全部标的、分数、原因与摘要；原始输入可按需展开。"""
    try:
        result = strength_scan.get_scan_run(run_id, include_source=include_source)
        return {"ok": True, **result} if result else err("扫描记录不存在", 404)
    except Exception:
        return err("读取扫描记录失败，详情见服务端日志", 500)


@bp.post("/api/strength-scan/runs/{run_id}/feedback")
def strength_scan_feedback(run_id: str, payload: dict):
    """保存人工反馈标签，随完整实验包一并导出。"""
    try:
        result = strength_scan.save_scan_feedback(
            run_id, str(payload.get("code", "")),
            str(payload.get("feedback_type", "")),
            str(payload.get("notes", "")),
        )
        return {"ok": True, **result}
    except ValueError as exc:
        return err(str(exc), 400)
    except Exception:
        return err("保存人工反馈失败，详情见服务端日志", 500)


@bp.post("/api/strength-scan/runs/{run_id}/evaluate")
def strength_scan_evaluate(run_id: str):
    """用信号之后的行情更新表现标签，不修改原始评分。"""
    try:
        return {"ok": True, **strength_scan.evaluate_scan_run(run_id)}
    except ValueError as exc:
        return err(str(exc), 404)
    except Exception:
        return err("更新扫描结果评价失败，详情见服务端日志", 500)


@bp.get("/api/strength-scan/runs/{run_id}/export")
def strength_scan_export(run_id: str):
    """导出完整 JSON 实验包，包含压缩前原始输入和后续评价行情。"""
    try:
        result = strength_scan.export_scan_run(run_id)
        if result is None:
            return err("扫描记录不存在", 404)
        return JSONResponse(
            content=result,
            headers={"Content-Disposition": f'attachment; filename="strength-scan-{run_id}.json"'},
        )
    except Exception:
        return err("导出扫描实验包失败，详情见服务端日志", 500)
