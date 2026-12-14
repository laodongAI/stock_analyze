"""本机鉴权密钥跨进程重启保持稳定。"""
import importlib.util
from pathlib import Path


def _load_auth_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_auth_secret_persists_across_module_restarts(tmp_path, monkeypatch):
    secret_file = tmp_path / "data_cache" / "auth.secret"
    monkeypatch.setenv("STOCK_ANALYZE_AUTH_SECRET_FILE", str(secret_file))
    monkeypatch.delenv("STOCK_ANALYZE_AUTH_TOKEN", raising=False)
    auth_path = Path(__file__).resolve().parents[1] / "backend" / "server" / "auth.py"

    first = _load_auth_module(auth_path, "auth_first_boot")
    first_token = first.current_token()
    assert len(first_token) >= 32
    assert secret_file.exists()

    # 模拟服务进程重启：重新加载模块，必须读取原密钥而不是重新生成。
    second = _load_auth_module(auth_path, "auth_second_boot")
    assert second.current_token() == first_token


def test_auth_cookie_is_http_only_and_root_scoped(tmp_path, monkeypatch):
    secret_file = tmp_path / "auth.secret"
    monkeypatch.setenv("STOCK_ANALYZE_AUTH_SECRET_FILE", str(secret_file))
    monkeypatch.delenv("STOCK_ANALYZE_AUTH_TOKEN", raising=False)
    auth_path = Path(__file__).resolve().parents[1] / "backend" / "server" / "auth.py"
    auth = _load_auth_module(auth_path, "auth_cookie_test")

    class Response:
        headers = {}

        def set_cookie(self, key, value, **kwargs):
            self.headers = {"key": key, "value": value, **kwargs}

    response = Response()
    auth.set_auth_cookie(response)
    assert response.headers["key"] == "sa_auth"
    assert response.headers["value"] == auth.current_token()
    assert response.headers["httponly"] is True
    assert response.headers["path"] == "/"
    assert response.headers["max_age"] == 7 * 86400

def test_strategy_v2_api_prefix_is_protected():
    auth_path = Path(__file__).resolve().parents[1] / "backend" / "server" / "auth.py"
    auth = _load_auth_module(auth_path, "auth_strategy_v2_test")
    assert "/api/v2/strategy" in auth._SENSITIVE_PREFIXES
