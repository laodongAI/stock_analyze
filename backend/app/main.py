"""FastAPI application factory and HTTP endpoint composition."""
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from api.auth.auth import set_auth_cookie
from app.worker_supervisor import STARTED_AT
from stock_analysis import cache as _cache, docstore, singleton, store
from .lifespan import lifespan
from .middleware import install_middleware
from .routers import include_routers
from .settings import DIST_DIR


def create_app() -> FastAPI:
    """Build the ASGI application without starting background workers at import."""
    app = FastAPI(title="可转债预警系统", docs_url=None, redoc_url=None, lifespan=lifespan)
    install_middleware(app)
    include_routers(app)

    @app.get("/api/auth/bootstrap")
    def auth_bootstrap():
        response = JSONResponse(content={"ok": True})
        return set_auth_cookie(response)

    @app.get("/health")
    def health():
        started = time.time()
        db_ok = False
        try:
            with store.connect() as connection:
                connection.execute("SELECT 1")
            db_ok = True
        except Exception:
            pass
        instance = singleton.instance_info()
        return JSONResponse(content={
            "ok": db_ok,
            "uptime_seconds": round(time.time() - STARTED_AT, 1),
            "db": db_ok,
            "redis": _cache.redis_ping(),
            "mongo": docstore.ping(),
            "calendar_loaded": store.is_calendar_loaded(),
            "singleton_owner": instance["owner"],
            "check_ms": round((time.time() - started) * 1000, 1),
        })

    @app.get("/")
    def home():
        index_path = DIST_DIR / "index.html"
        if not index_path.is_file():
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": "前端尚未构建：请在 frontend/ 执行 npm run build"},
            )
        response = FileResponse(str(index_path), headers={"Cache-Control": "no-cache"})
        return set_auth_cookie(response)

    assets_dir = DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        from stock_analysis.log import get_logger

        get_logger("api").exception("未处理异常 %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"ok": False, "error": "服务内部错误，详情见服务端日志"})

    return app


app = create_app()
