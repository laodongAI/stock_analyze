"""HTTP middleware registration for the FastAPI application."""
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.auth.auth import _SENSITIVE_PREFIXES, _auth_token
from stock_analysis.performance import record_timing


def install_middleware(app: FastAPI) -> None:
    """Install middleware in the same registration order as the legacy app."""

    @app.middleware("http")
    async def performance_timing(request: Request, call_next):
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
        if request.url.path.startswith(_SENSITIVE_PREFIXES):
            if request.cookies.get("sa_auth") != _auth_token:
                return JSONResponse(
                    status_code=401,
                    content={"ok": False, "error": "未授权访问：请从系统页面操作，并刷新页面后重试"},
                )
        return await call_next(request)
