# -*- coding: utf-8 -*-
"""FastAPI 应用组装（替代 Flask app.py 的 Web 层）。

- API 端点由 backend/server/routers/* 提供；行情路由 quotes.bp 同时承载可转债行为规律研究接口；
- 鉴权 middleware：敏感前缀校验 sa_auth cookie（/health 与根路径豁免）；
- 静态资源：Vue3 构建产物 dist/（旧 static/ 前端已于 2026-11-12 退役删除，git 历史即回退点）；
- 启动钩子：start_background_services()（8 个后台线程，与 Flask 版完全相同）。
"""
import os
import time

from stock_analysis.performance import record_timing

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import _auth_token, _SENSITIVE_PREFIXES, set_auth_cookie
from .routers import backtest, client, em, favorites_backtest, manual_paper, ops, paper_methods, paper_reports, paper_watchlist, quotes, strength_scan, strategy_sets, trade
# 仅 /health 需要的依赖在此导入；后台线程模块（terms/t0/selfopt 等）由 state.py 统一装配
from stock_analysis import cache as _cache, docstore, singleton, store
from .state import (STARTED_AT, engine, start_background_services,
                    stop_background_services)  # noqa: F401
from backend.strategy_v2.api.router import bp as strategy_v2_bp

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")     # Vue3 构建产物（唯一前端，旧 static 已退役）

app = FastAPI(title="可转债预警系统", docs_url=None, redoc_url=None)


@app.middleware("http")
async def performance_timing(request: Request, call_next):
    """记录每个 API 路由总耗时；路由模板避免按证券代码产生高基数指标。"""
    started = time.perf_counter()
    failed = False
    try:
        return await call_next(request)
    except Exception:
        failed = True
        raise
    finally:
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        record_timing(f"api:{path}", (time.perf_counter() - started) * 1000, error=failed)

@app.middleware("http")
async def sensitive_auth(request: Request, call_next):
    """敏感前缀鉴权（原 Flask before_request 平移，语义一致）。"""
    if request.url.path.startswith(_SENSITIVE_PREFIXES):
        if request.cookies.get("sa_auth") != _auth_token:
            return JSONResponse(status_code=401,
                                content={"ok": False,
                                         "error": "未授权访问：请从系统页面操作，并刷新页面后重试"})
    return await call_next(request)

for router in (quotes.bp, backtest.bp, favorites_backtest.bp, manual_paper.bp, paper_watchlist.bp, paper_reports.bp, paper_methods.bp, strength_scan.bp, strategy_sets.bp, strategy_v2_bp, trade.bp, em.bp, client.bp, ops.bp):
    app.include_router(router)



@app.get("/api/auth/bootstrap")
def auth_bootstrap():
    """开发代理与入口页直达场景统一获取 HttpOnly 鉴权 Cookie。

    Vite 5173 的根页面由开发服务器提供，不会经过 FastAPI GET /；
    因此首次 API 请求前必须通过同源代理显式签发 Cookie。
    """
    response = JSONResponse(content={"ok": True})
    return set_auth_cookie(response)


@app.get("/health")
def health():
    """存活与依赖健康（鉴权豁免：探活必须无凭证可调）。"""
    started = time.time()
    db_ok = False
    try:
        with store.connect() as c:
            c.execute("SELECT 1")
        db_ok = True
    except Exception:
        pass
    inst = singleton.instance_info()
    return JSONResponse(content={
        "ok": db_ok,
        "uptime_seconds": round(time.time() - STARTED_AT, 1),
        "db": db_ok,
        "redis": _cache.redis_ping(),
        "mongo": docstore.ping(),
        "calendar_loaded": store.is_calendar_loaded(),
        "singleton_owner": inst["owner"],
        "check_ms": round((time.time() - started) * 1000, 1),
    })


@app.get("/")
def home():
    """入口页 + 种下鉴权 cookie（HttpOnly/SameSite=Lax/7天）。"""
    index_path = os.path.join(DIST_DIR, "index.html")
    if not os.path.isfile(index_path):
        # 旧前端已退役：dist 未构建时明确报错并给出构建指引（不再静默回退）
        return JSONResponse(status_code=503,
                            content={"ok": False,
                                     "error": "前端尚未构建：请在 frontend/ 执行 npm run build"})
    # index.html 永远重新验证（不可启发式缓存）：Vue 构建后 hash 变化必须立刻生效；
    # assets/*.js 带 content hash，可由浏览器长缓存
    resp = FileResponse(index_path, headers={"Cache-Control": "no-cache"})
    return set_auth_cookie(resp)


# 静态资源：Vue 构建产物（/assets/*）
if os.path.isdir(os.path.join(DIST_DIR, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST_DIR, "assets")), name="assets")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底异常处理：统一 {"ok": false, "error": ...}，不回传 traceback（审计 C19）。"""
    from stock_analysis.log import get_logger
    get_logger("api").exception("未处理异常 %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500,
                        content={"ok": False, "error": "服务内部错误，详情见服务端日志"})


@app.on_event("startup")
def _startup():
    # 日志初始化与后台线程：与 Flask 版语义一致（幂等，显式触发）
    start_background_services()


@app.on_event("shutdown")
def _shutdown():
    """FastAPI优雅关闭时停止本轮可控后台服务。"""
    stop_background_services()
