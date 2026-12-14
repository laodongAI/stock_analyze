# -*- coding: utf-8 -*-
"""系统运维路由（自 ops_api.py 平移）：/api/ops/* 7 端点。仅本机使用。"""
from fastapi import APIRouter, Body, Query, Request

from server.responses import err
from stock_analysis import docstore, ops, store, indicator_cache, incremental_indicators, market_sync, performance
from stock_analysis import data_audit, http as http_client, bond_announcements
from stock_analysis import cb_events, data, bonds
from stock_analysis.log import get_logger

log = get_logger("api.ops")

bp = APIRouter()


@bp.get("/api/ops/overview")
def overview():
    """运维总览：应用信息、缓存状态、归档库状态、三个服务状态。"""
    try:
        return ops.overview()
    except Exception as exc:
        log.exception("读取运维总览失败")
        return err(f"读取运维状态失败：{exc}", 500)


@bp.get("/api/ops/status")
def status():
    """查询全部服务状态（轻量接口，供前端定时轮询）。"""
    try:
        return {"ok": True, "services": [ops.status(name) for name in ops.SERVICES]}
    except Exception as exc:
        log.exception("读取服务状态失败")
        return err(f"读取服务状态失败：{exc}", 500)


@bp.post("/api/ops/service/{name}/start")
def service_start(name: str):
    try:
        return ops.start(name)
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("启动服务 %s 失败", name)
        return err(f"启动服务失败：{exc}", 500)


@bp.post("/api/ops/service/{name}/stop")
def service_stop(name: str):
    try:
        return ops.stop(name)
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("停止服务 %s 失败", name)
        return err(f"停止服务失败：{exc}", 500)


@bp.post("/api/ops/service/{name}/restart")
def service_restart(name: str):
    try:
        return ops.restart(name)
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("重启服务 %s 失败", name)
        return err(f"重启服务失败：{exc}", 500)


@bp.get("/api/ops/logs/{name}")
def logs(name: str, lines: int = Query(default=80)):
    """查看服务日志尾部内容（lines 默认 80，最大 200）。"""
    try:
        return {"ok": True, **ops.tail_log(name, int(lines))}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("读取日志 %s 失败", name)
        return err(f"读取日志失败：{exc}", 500)


@bp.get("/api/ops/datafeeds")
def datafeeds():
    """数据采集接口健康监测（用户需求：采集链路的关键保障）。

    对三类采集源各做一次真实轻量探活（3 秒超时），测量延迟并报告最近
    一次缓存年龄。返回 {feeds: [{name, ok, latency_ms, detail, stale_seconds}]}。
    """
    import time as _t

    from stock_analysis import bonds as _bonds

    def _ping(name, fn):
        t0 = _t.perf_counter()
        try:
            fn()
            return {"name": name, "ok": True,
                    "latency_ms": round((_t.perf_counter() - t0) * 1000),
                    "detail": "", "stale_seconds": None}
        except Exception as exc:
            return {"name": name, "ok": False,
                    "latency_ms": round((_t.perf_counter() - t0) * 1000),
                    "detail": str(exc)[:160], "stale_seconds": None}

    feeds = [
        _ping("东财·实时快照(bond_spot)", lambda: _bonds.fetch_bond_spot()),
        _ping("东财·比价表(comparison)", lambda: _bonds.fetch_comparison()),
        _ping("东财·指数分钟(15)", lambda: _bonds.fetch_index_minute("000001", "15")),
    ]
    # 本地缓存年龄（与探活独立：缓存可用时即使网络断也能读本地沉淀）
    for key, label in [("bond_spot", "快照缓存"), ("bond_comparison", "比价缓存")]:
        feeds.append({"name": f"{label}新鲜度({key})", "ok": store.ttl_age(key) is not None,
                      "latency_ms": 0, "detail": "",
                      "stale_seconds": store.ttl_age(key)})
    return {"ok": True, "feeds": feeds}


@bp.post("/api/ops/data-scope/sync")
def sync_data_scope():
    """刷新可转债档案，再按有效转债关联范围同步正股行业；不扫描全市场成分股。"""
    try:
        from stock_analysis.bonds import sync_bond_profiles, sync_stock_industries
        profile = sync_bond_profiles()
        if not profile.get("sync_complete"):
            return err(
                f"可转债档案同步不完整（接口总数 {profile.get('source_total', 0)}，"
                f"已写入 {profile.get('upserted', 0)}），为避免基于残缺标的池扩展采集，"
                "本次跳过正股/板块范围更新。"
            )
        mapped = sync_stock_industries()
        from stock_analysis.data_scope import effective_sector_scope
        scope = effective_sector_scope()
        return {
            "ok": True,
            "profile": profile,
            "industry_changed": mapped,
            "scope": scope,
        }
    except Exception as exc:
        log.exception("刷新可转债关联数据范围失败")
        return err(f"刷新数据范围失败：{exc}", 500)


@bp.get("/api/ops/data-scope")
def data_scope_status():
    """当前有效可转债驱动的正股/板块采集范围与行业映射覆盖率。"""
    try:
        from stock_analysis.data_scope import effective_bond_stock_scope, effective_sector_scope
        bonds = effective_bond_stock_scope()
        sectors = effective_sector_scope()
        return {
            "ok": True,
            "as_of": bonds["as_of"],
            "source": bonds["source"],
            "active_bond_count": bonds["bond_count"],
            "unmapped_bond_count": bonds["unmapped_bond_count"],
            "unmapped_bond_codes": bonds["unmapped_bond_codes"],
            "underlying_stock_count": bonds["stock_count"],
            "mapped_stock_count": sectors["mapped_stock_count"],
            "unmapped_stock_count": sectors["unmapped_stock_count"],
            "unmapped_stock_codes": sectors["unmapped_stock_codes"],
            "sector_count": sectors["sector_count"],
            "sector_names": sectors["sector_names"],
            "maintenance": __import__("stock_analysis.data_scope", fromlist=["data_scope_status"]).data_scope_status(),
        }
    except Exception as exc:
        log.exception("读取可转债关联数据范围失败")
        return err(f"读取数据范围失败：{exc}", 500)


@bp.post("/api/ops/data-scope/start")
def start_data_scope_maintenance():
    """启动每日数据范围维护后台任务。"""
    try:
        from stock_analysis.data_scope import start_data_scope_sync
        return {"ok": True, "maintenance": start_data_scope_sync()}
    except Exception as exc:
        log.exception("启动数据范围维护任务失败")
        return err(f"启动数据范围维护任务失败：{exc}", 500)


@bp.post("/api/ops/data-scope/stop")
def stop_data_scope_maintenance():
    """停止数据范围维护任务；若同步调用尚未返回则明确报告停止超时。"""
    try:
        from stock_analysis.data_scope import stop_data_scope_sync
        result = stop_data_scope_sync(10.0)
        return {"ok": bool(result.get("stopped")), "maintenance": result}
    except Exception as exc:
        log.exception("停止数据范围维护任务失败")
        return err(f"停止数据范围维护任务失败：{exc}", 500)


@bp.post("/api/ops/data-scope/retry")
def retry_data_scope_maintenance():
    """立即重试数据范围维护；仍在运行时先停止等待线程，再重新启动。"""
    try:
        from stock_analysis.data_scope import retry_data_scope_sync
        return {"ok": True, "maintenance": retry_data_scope_sync()}
    except Exception as exc:
        log.exception("重试数据范围维护任务失败")
        return err(f"重试数据范围维护任务失败：{exc}", 500)


@bp.get("/api/ops/alerts")
def alerts(limit: int = Query(default=100), code: str | None = Query(default=None)):
    """读取 MongoDB 中的预警历史（limit/code 过滤）。"""
    try:
        rows = docstore.recent_alerts(limit, code)
        return {"ok": True, "available": docstore.available(), "items": rows}
    except Exception as exc:
        log.exception("读取预警历史失败")
        return err(f"读取预警历史失败：{exc}", 500)


@bp.get("/api/ops/performance")
def performance_metrics():
    """后端性能诊断：API/数据库/指标/图表/同步耗时、缓存与真实 tick 状态。"""
    import os
    import psutil

    process = psutil.Process(os.getpid())
    return {
        "ok": True,
        "performance": performance.performance_snapshot(),
        "indicator_cache": indicator_cache.indicator_cache_info(),
        "incremental_indicators": incremental_indicators.incremental_indicator_info(),
        "market_sync": market_sync.status(),
        "tick_store": store.tick_status(),
        "tick_database": store.market_tick_health(),
        "process": {
            "pid": process.pid,
            "rss_mb": round(process.memory_info().rss / 1024 / 1024, 1),
            "threads": process.num_threads(),
        },
    }


@bp.post("/api/ops/performance/frontend")
async def ingest_frontend_performance(request: Request):
    """接收前端低基数性能样本；仅保存耗时与错误标记，不接收业务数据。"""
    import math
    import re

    try:
        payload = await request.json()
        metrics = payload.get("metrics", []) if isinstance(payload, dict) else []
        if not isinstance(metrics, list):
            return err("metrics 必须是数组")
        accepted = 0
        for item in metrics[:100]:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            kind = item.get("kind", "timing")
            value = item.get("value") if kind == "gauge" else item.get("duration_ms")
            if (not isinstance(name, str) or
                    not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name) or
                    isinstance(value, bool) or
                    not isinstance(value, (int, float)) or
                    not math.isfinite(value) or value < 0 or value > 120000):
                continue
            if kind == "gauge":
                performance.record_gauge(f"frontend:{name}", float(value))
            elif kind == "timing":
                performance.record_timing(
                    f"frontend:{name}", float(value), error=bool(item.get("error"))
                )
            else:
                continue
            accepted += 1
        return {"ok": True, "accepted": accepted}
    except Exception as exc:
        log.warning("接收前端性能样本失败：%s", exc)
        return err("前端性能样本格式无效")


# ---------------- 数据完整性审查与缺口回补（用户 2026-11-20） ----------------

@bp.get("/api/data/audit")
def data_audit_view():
    """全量数据覆盖审计：分钟K覆盖矩阵/缺口日/快照与日频类状态。"""
    try:
        return data_audit.audit_all()
    except Exception as exc:
        log.exception("数据审计失败")
        return err(str(exc))


@bp.post("/api/data/backfill")
def data_backfill(body: dict = Body(default={})):
    """启动缺口回补（单飞）：body.key = bond_5min / stock_5min / index_5min。"""
    key = str(body.get("key", "")).strip()
    try:
        return data_audit.start_backfill(key)
    except ValueError as e:
        return err(str(e))
    except Exception as exc:
        log.exception("启动回补失败")
        return err(str(exc))


@bp.get("/api/data/backfill/status")
def data_backfill_status():
    return data_audit.backfill_status()


@bp.post("/api/data/backfill/stop")
def data_backfill_stop():
    return data_audit.stop_backfill()


# ---------------- 转债事件证据与正股日线同步（2026-12-14 数据源整合） ----------------

@bp.post("/api/data/cb-events/sync")
def cb_events_sync():
    """手动触发一轮东财数据中心转债事件同步（强赎/回售/退市 → 事件历史表）。

    幂等：公告字段无变化的标的自动跳过，可安全重复调用。
    """
    try:
        return {"ok": True, **cb_events.sync_events()}
    except Exception as exc:
        log.exception("转债事件同步失败")
        return err(str(exc))


@bp.get("/api/data/cb-events/status")
def cb_events_status_view():
    """最近一轮事件同步结果 + 当前强赎风险标的数（供数据质量页展示）。"""
    try:
        return {"ok": True, **cb_events.status(),
                "redeem_risk_count": len(cb_events.redeem_risk_map())}
    except Exception as exc:
        log.exception("转债事件状态读取失败")
        return err(str(exc))


@bp.post("/api/data/stock-dailies/sync")
def stock_dailies_sync(body: dict = Body(default={})):
    """手动触发全市场正股日线批量同步落库（body.limit 可限制只同步前 N 只）。"""
    try:
        limit = body.get("limit")
        return {"ok": True, **data.sync_stock_dailies(
            limit=int(limit) if limit else None)}
    except Exception as exc:
        log.exception("正股日线批量同步失败")
        return err(str(exc))


@bp.post("/api/data/bond-minutes/sync")
def bond_minutes_sync(body: dict = Body(default={})):
    """手动触发全市场转债 15/30 分钟线批量沉淀（body.periods 可自定义周期）。

    参数:
        periods: 周期列表，默认 ["15","30"]；仅接受 1/5/15/30/60。
    """
    periods = body.get("periods") or ["15", "30"]
    if not isinstance(periods, list) or not all(str(p) in {"1", "5", "15", "30", "60"}
                                               for p in periods):
        return err("periods 必须是 1/5/15/30/60 的列表")
    try:
        return {"ok": True, **bonds.sync_bond_minute_periods(periods=[str(p) for p in periods])}
    except Exception as exc:
        log.exception("转债多周期分钟线批量沉淀失败")
        return err(str(exc))



@bp.get("/api/ops/http-logging")
def http_logging_status():
    """读取全局 HTTP 请求/响应诊断日志开关。"""
    return {"ok": True, **http_client.http_logging_status()}


@bp.post("/api/ops/http-logging")
def set_http_logging(body: dict = Body(default={})):
    """运行时开启/关闭 HTTP 请求/响应详细日志；只影响后续请求。"""
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return err("enabled 必须是布尔值")
    try:
        return {"ok": True, **http_client.set_http_logging_enabled(enabled)}
    except Exception:
        log.exception("更新 HTTP 诊断日志开关失败")
        return err("更新 HTTP 诊断日志开关失败")



@bp.get("/api/data/announcements/status")
def announcement_status():
    """发行人公告采集覆盖与待复核数量。"""
    try:
        return {"ok": True, **bond_announcements.announcement_sync_status()}
    except Exception as exc:
        log.exception("读取公告采集状态失败")
        return err(str(exc))


@bp.get("/api/data/announcements/review-queue")
def announcement_review_queue(limit: int = Query(default=100)):
    """只读公告待复核列表；确认/入库生命周期事件需单独审核流程。"""
    try:
        return {"ok": True, "items": bond_announcements.list_review_queue(limit)}
    except Exception as exc:
        log.exception("读取公告复核队列失败")
        return err(str(exc))


@bp.get("/api/ops/quote-interval")
def quote_interval_get():
    """需求3：读取行情同步周期（10/20/30 秒）与当前生效值。"""
    return {"ok": True, "interval": market_sync.get_quote_interval(),
            "valid": list(market_sync.VALID_QUOTE_INTERVALS)}


@bp.post("/api/ops/quote-interval")
def quote_interval_set(body: dict = Body(default={})):
    """需求3：设置行情同步周期并立即触发一次全量同步。请求体: {seconds: 10|20|30}"""
    try:
        return market_sync.set_quote_interval(int(body.get("seconds", 0)))
    except (TypeError, ValueError) as exc:
        return err(str(exc) or "seconds 必须是 10/20/30 的整数")
    except Exception as exc:
        log.exception("设置行情同步周期失败")
        return err(f"设置失败：{exc}")
