# -*- coding: utf-8 -*-
"""本机鉴权。

sa_auth 使用跨进程、跨重启稳定的本机密钥，避免服务重启后浏览器 Cookie
仍有效但服务端 token 已轮换，造成持续 401。多实例部署可通过环境变量显式共享密钥。
"""
import os
import secrets
from pathlib import Path

_AUTH_COOKIE = "sa_auth"
_SENSITIVE_PREFIXES = ("/api/em/", "/api/trade/", "/api/ops/", "/api/client/",
                       "/api/v1/risk", "/api/selfopt", "/api/data/", "/api/v2/strategy")
_COOKIE_MAX_AGE = 7 * 86400


def _load_or_create_token() -> str:
    """读取稳定鉴权密钥；首次启动原子创建，禁止读写失败时静默轮换。"""
    configured = os.environ.get("STOCK_ANALYZE_AUTH_TOKEN", "").strip()
    if configured:
        if len(configured) < 32:
            raise RuntimeError("STOCK_ANALYZE_AUTH_TOKEN 长度至少需要 32 个字符")
        return configured

    default_path = Path(__file__).resolve().parents[3] / "data_cache" / "auth.secret"
    secret_path = Path(os.environ.get("STOCK_ANALYZE_AUTH_SECRET_FILE", str(default_path)))
    secret_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        # x 模式使用 O_EXCL，多个 worker/进程首次启动时只有一个能创建成功。
        with secret_path.open("x", encoding="utf-8") as f:
            token = secrets.token_urlsafe(48)
            f.write(token + "\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            secret_path.chmod(0o600)
        except OSError:
            # Windows 不支持 POSIX chmod 权限语义；文件仍由当前用户目录保护。
            pass
        return token
    except FileExistsError:
        token = secret_path.read_text(encoding="utf-8").strip()
        if len(token) < 32:
            raise RuntimeError(f"鉴权密钥文件内容无效：{secret_path}")
        return token
    except OSError as exc:
        raise RuntimeError(
            f"无法读取或创建鉴权密钥文件 {secret_path}；为避免重启后会话失效，拒绝生成临时密钥"
        ) from exc


_auth_token = _load_or_create_token()


def set_auth_cookie(response):
    """入口页重新签发同一稳定 token；服务重启后原 Cookie 仍然有效。"""
    response.set_cookie(
        _AUTH_COOKIE, _auth_token, httponly=True, samesite="Lax",
        max_age=_COOKIE_MAX_AGE, path="/",
    )
    return response


def current_token() -> str:
    return _auth_token
