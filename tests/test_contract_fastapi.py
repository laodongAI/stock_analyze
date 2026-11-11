# -*- coding: utf-8 -*-
"""FastAPI 迁移契约测试：不进 with 上下文（不触发 startup 后台线程），纯 HTTP 层。

覆盖：鉴权行为、/health、端点存在性与响应形状（{"ok"/"error"}）、错误形状统一。
"""
import os

import pytest

# 保证从项目根导入（pytest 任意工作目录都可用）
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("SA_AUTOSTART", "0")   # 双保险：契约测试不拉起外部服务

import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.app import app  # noqa: E402

_EMPTY = pd.DataFrame(columns=["code", "name", "trade", "changepercent", "open",
                               "high", "low", "volume", "amount", "date"])


@pytest.fixture(autouse=True)
def _stub_network(monkeypatch):
    """数据层网络函数打桩：契约测试只验证 HTTP 层形状，绝不触网/不等待重试。"""
    from stock_analysis import bonds

    def _empty_df(*a, **k):
        return _EMPTY.copy()

    def _empty_comp(*a, **k):
        return _EMPTY.copy()

    def _raise(*a, **k):
        raise RuntimeError("network disabled in contract tests")

    monkeypatch.setattr(bonds, "fetch_bond_spot", _empty_df)
    monkeypatch.setattr(bonds, "fetch_comparison", _empty_comp)
    monkeypatch.setattr(bonds, "fetch_bond_kline", _raise)
    monkeypatch.setattr(bonds, "fetch_bond_daily", _raise)
    monkeypatch.setattr(bonds, "fetch_index_kline", _raise)
    monkeypatch.setattr(bonds, "fetch_index_daily", _raise)
    monkeypatch.setattr("stock_analysis.data.fetch_stock_kline", _raise)


client = TestClient(app)


def _auth():
    """模拟 GET / 种 cookie 后的已授权态。"""
    r = client.get("/")
    assert r.status_code in (200, 503), "入口页应 200（dist/legacy 存在）或 503（未构建）"
    return {"Cookie": r.headers.get("set-cookie", "").split(";")[0]}


def test_home_seeds_auth_cookie():
    r = client.get("/")
    assert "sa_auth=" in (r.headers.get("set-cookie") or "")


def test_sensitive_endpoint_requires_auth():
    # 独立无 cookie 客户端：同 TestClient 的 cookie jar 在前面测试种下 cookie 后会全带
    fresh = TestClient(app)
    r = fresh.get("/api/trade/status")
    assert r.status_code == 401
    body = r.json()
    assert body["ok"] is False and "未授权" in body["error"]


def test_health_no_auth_needed():
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert "ok" in body and "db" in body and "singleton_owner" in body


def test_quotes_endpoint_shape():
    """鉴权后 /api/overview 应返回 dict 且带 trading/indices 字段。"""
    h = _auth()
    r = client.get("/api/overview", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "trading" in body and "indices" in body and "alerts" in body


def test_bonds_search_local_path():
    """搜索路径走本地 universe（毫秒级、无网络），契约测试安全。"""
    h = _auth()
    r = client.get("/api/bonds?q=118062", headers=h)
    assert r.status_code == 200
    body = r.json()
    # 搜索路径返回数组（旧契约）或 {rows,total}（新分页契约）均可
    assert isinstance(body, list) or "rows" in body


def test_bonds_invalid_page():
    h = _auth()
    r = client.get("/api/bonds?page=0", headers=h)
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_terms_endpoint_shape():
    h = _auth()
    r = client.get("/api/terms", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is True and "rows" in body


def test_selfopt_report_shape():
    h = _auth()
    r = client.get("/api/selfopt/report", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is True and "best" in body and "ranking" in body


def test_code_validation_rejects_non_numeric():
    h = _auth()
    r = client.get("/api/quad?code=abc123", headers=h)
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_backtest_missing_code():
    h = _auth()
    r = client.post("/api/backtest", json={}, headers=h)
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_trade_estimate_shape():
    """估算端点在无持仓/无价格时也应返回可判定结构（200 或 400 均带 ok 字段）。"""
    h = _auth()
    r = client.post("/api/trade/estimate",
                    json={"side": "buy", "code": "000000", "ratio": "1/4"}, headers=h)
    assert r.status_code in (200, 400)
    body = r.json()
    assert "ok" in body or "error" in body


def test_scan_endpoint_shape():
    h = _auth()
    r = client.post("/api/scan", headers=h)
    assert r.status_code == 200
    assert "started" in r.json()


def test_client_status_shape():
    h = _auth()
    r = client.get("/api/client/status", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert "phase" in body


def test_em_status_shape():
    h = _auth()
    r = client.get("/api/em/status", headers=h)
    assert r.status_code in (200, 500)
    body = r.json()
    assert "ok" in body or "error" in body


def test_ops_overview_shape():
    h = _auth()
    r = client.get("/api/ops/overview", headers=h)
    assert r.status_code == 200


def test_strategies_registry_shape():
    h = _auth()
    r = client.get("/api/strategies", headers=h)
    assert r.status_code == 200
    assert "strategies" in r.json()


def test_macro_state_shape():
    h = _auth()
    r = client.get("/api/macro/state", headers=h)
    assert r.status_code in (200, 500)
    body = r.json()
    assert "macro" in body or "error" in body


def test_opening_requires_valid_code():
    h = _auth()
    r = client.get("/api/opening?code=12345", headers=h)
    assert r.status_code == 400
