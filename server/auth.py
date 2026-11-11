# -*- coding: utf-8 -*-
"""本机鉴权（Flask before_request 的 FastAPI 版，middleware 在 app.py 注册）。

规则与原版一致：
  - sa_auth cookie 由 GET / 种下（HttpOnly + SameSite=Lax，7 天），token 进程启动随机；
  - 敏感前缀（/api/em /api/trade /api/ops /api/client /api/selfopt）必须携带匹配 cookie；
  - /health 与静态资源天然豁免（不在前缀内）。
"""
import secrets

_AUTH_COOKIE = "sa_auth"
_auth_token = secrets.token_urlsafe(32)
_SENSITIVE_PREFIXES = ("/api/em/", "/api/trade/", "/api/ops/", "/api/client/", "/api/selfopt")


def set_auth_cookie(response):
    """GET / 时把 token 种进 HttpOnly cookie（与原版语义一致）。"""
    response.set_cookie(_AUTH_COOKIE, _auth_token, httponly=True, samesite="Lax",
                        max_age=7 * 86400)
    return response


def current_token() -> str:
    return _auth_token
