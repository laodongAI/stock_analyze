# -*- coding: utf-8 -*-
"""FastAPI 应用组装（替代 Flask app.py 的 Web 层）。

- 64 个端点全部由 server/routers/* 提供（业务逻辑与 Flask 版一致）；
- 鉴权 middleware：敏感前缀校验 sa_auth cookie（/health 与根路径豁免）；
- 静态资源：Vue3 构建产物 dist/（未构建时回退旧 static/ 供双跑对比）；
- 启动钩子：start_background_services()（8 个后台线程，与 Flask 版完全相同）。
"""
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import _auth_token, _SENSITIVE_PREFIXES, set_auth_cookie
from .routers import backtest, client, em, ops, quotes, trade
from stock_analysis import cache as _cache, docstore, singleton, store, terms, t0, selfopt
from .state import STARTED_AT, engine, start_background_services  # noqa: F401

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST_DIR = os.path.join(BASE_DIR, "server", "dist")     # Vue3 构建产物
LEGACY_STATIC = os.path.join(BASE_DIR, "static")        # 旧前端（退役前回退用）

app = FastAPI(title="可转债预警系统", docs_url=None, redoc_url=None)


@app.middleware("http")
async def sensitive_auth(request: Request, call_next):
    """敏感前缀鉴权（原 Flask before_request 平移，语义一致）。"""
    if request.url.path.startswith(_SENSITIVE_PREFIXES):
        if request.cookies.get("sa_auth") != _auth_token:
            return JSONResponse(status_code=401,
                                content={"ok": False,
                                         "error": "未授权访问：请从系统页面操作，并刷新页面后重试"})
    return await call_next(request)

for router in (quotes.bp, backtest.bp, trade.bp, em.bp, client.bp, ops.bp):
    app.include_router(router)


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
    if os.path.isfile(index_path):
        # index.html 永远重新验证（不可启发式缓存）：Vue 构建后 hash 变化必须立刻生效；
        # assets/*.js 带 content hash，可由浏览器长缓存
        resp = FileResponse(index_path, headers={"Cache-Control": "no-cache"})
    else:
        # Vue dist 未构建：回退旧前端（双跑护栏，退役步骤删除）
        legacy = os.path.join(LEGACY_STATIC, "index.html")
        if os.path.isfile(legacy):
            resp = FileResponse(legacy)
        else:
            return JSONResponse(status_code=503,
                                content={"ok": False, "error": "前端尚未构建：请先执行前端构建步骤"})
    return set_auth_cookie(resp)


# 静态资源：优先 Vue 构建产物（/assets/*），回退旧 static
if os.path.isdir(os.path.join(DIST_DIR, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST_DIR, "assets")), name="assets")
elif os.path.isdir(LEGACY_STATIC):
    app.mount("/static", StaticFiles(directory=LEGACY_STATIC), name="static")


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
