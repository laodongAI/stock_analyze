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
from fastapi.testclient import TestClient  # noqa: E402  (pytest 已在文件顶部导入)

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


def test_replay_kline_endpoints_return_historical_bars(monkeypatch):
    """两类复盘接口均返回标准多面板K线结构；运行实例成交严格按run_id过滤。"""
    from server.routers import strategy_sets as replay_router
    from stock_analysis import store, strategy_run_ledger

    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-12-01 09:35:00", periods=5, freq="5min"),
        "open": [100, 101, 102, 101, 103],
        "close": [101, 102, 101, 103, 104],
        "high": [102, 103, 103, 104, 105],
        "low": [99, 100, 100, 100, 102],
        "volume": [1000, 1200, 900, 1500, 1600],
    })
    monkeypatch.setattr(store, "load_minute", lambda *args, **kwargs: frame.copy())
    monkeypatch.setattr(strategy_run_ledger, "list_fills", lambda run_id, limit=2000: [{
        "run_id": run_id, "fill_id": "fill-1", "code": "123456", "side": "BUY",
        "bar_end": "2026-12-01 09:35:00", "price": 101.0, "quantity": 10,
    }])
    headers = _auth()
    run_response = client.get(
        "/api/strategy/runs/run-replay-contract/replay-kline?code=123456&day=2026-12-01",
        headers=headers,
    )
    assert run_response.status_code == 200
    run_body = run_response.json()
    assert run_body["run_id"] == "run-replay-contract"
    assert run_body["fill_count"] == 1
    assert len(run_body["times"]) == 5
    assert len(run_body["indicators"]["dif"]) == 5
    assert run_body["trades"][0]["entry_price"] == 101.0

    backtest_response = client.get(
        "/api/backtest/replay-kline?code=123456&start_day=2026-12-01&entry_time=2026-12-01T09:35:00&entry_price=101",
        headers=headers,
    )
    assert backtest_response.status_code == 200
    backtest_body = backtest_response.json()
    assert backtest_body["source"] == "backtest"
    assert len(backtest_body["times"]) == 5
    assert backtest_body["trades"][0]["entry_price"] == 101.0


def test_backtest_replay_kline_rejects_invalid_code():
    """回测复盘接口先校验代码，不允许非法代码触发行情读取。"""
    response = client.get(
        "/api/backtest/replay-kline?code=BAD&start_day=2026-12-01",
        headers=_auth(),
    )
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert "6位数字" in body["error"]


def test_strategy_run_replay_kline_rejects_invalid_code():
    """运行实例复盘K线必须校验债券代码，错误参数不应访问账本或行情库。"""
    headers = _auth()
    response = client.get(
        "/api/strategy/runs/nonexistent/replay-kline?code=ABC&day=2026-12-01",
        headers=headers,
    )
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert "6位数字" in body["error"]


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


def test_scan_interval_get_set_validate():
    """扫描周期契约：GET 返回当前值+白名单；白名单外 400；合法值设置后可读回。"""
    h = _auth()
    r = client.get("/api/scan/interval", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["interval"] in body["choices"]
    assert set(body["choices"]) == {5, 10, 20, 30, 60}
    # 白名单外（7 秒）必须 400 且错误形状统一
    r2 = client.post("/api/scan/interval", json={"interval": 7}, headers=h)
    assert r2.status_code == 400
    assert r2.json()["ok"] is False and "error" in r2.json()
    # 合法值生效并可读回；测试结束恢复默认 60 秒，不影响其他用例与真实服务
    r3 = client.post("/api/scan/interval", json={"interval": 30}, headers=h)
    assert r3.status_code == 200 and r3.json()["interval"] == 30
    assert client.get("/api/scan/interval", headers=h).json()["interval"] == 30
    client.post("/api/scan/interval", json={"interval": 60}, headers=h)


def test_quad_swr_cache_and_shape(monkeypatch):
    """quad 契约（2026-11-17 SWR 提速）：四图抓取失败进 errors 不 500；
    二连击命中响应缓存返回同一份对象（点击切换秒开的服务端依据）。"""
    from server import helpers as srv_helpers
    from server.routers import quotes as q
    from stock_analysis import attribution, bonds, data, store

    def _raise(*a, **k):
        raise RuntimeError("network disabled in contract tests")

    # quotes/helpers 模块级绑定的抓取函数逐个打桩（from-import 不受 bonds 层补丁影响）
    monkeypatch.setattr(bonds, "fetch_bond_kline_initial_page", _raise)
    monkeypatch.setattr(bonds, "fetch_index_kline_initial_page", _raise)
    monkeypatch.setattr(data, "fetch_stock_kline_initial_page", _raise)
    monkeypatch.setattr(q, "fetch_index_kline", _raise)
    monkeypatch.setattr(q, "fetch_stock_kline", _raise)
    monkeypatch.setattr(q, "fetch_stock_industry", lambda code: "测试行业")
    monkeypatch.setattr(q, "fetch_sector_daily", _raise)
    monkeypatch.setattr(srv_helpers, "fetch_index_daily", _raise)
    monkeypatch.setattr(srv_helpers, "fetch_index_kline", _raise)
    monkeypatch.setattr(attribution, "compute_attribution_cached",
                        lambda code, stock_code=None: {"ok": False, "reason": "stub"})
    # 隔离 Redis，确保冷启动并验证 L1 响应缓存；同时避免测试数据污染运行中的服务。
    monkeypatch.setattr(store._cache, "cache_get", lambda key: store._cache.MISS)
    monkeypatch.setattr(store._cache, "cache_set", lambda key, value, seconds: None)
    # 清响应缓存保证冷启动（L1；Redis 已隔离）
    with store._ttl_lock:
        store._ttl_cache.pop("quad_resp_118062_15", None)

    h = _auth()
    r = client.get("/api/quad?code=118062&period=15", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["info"]["code"] == "118062" and body["period"] == "15"
    assert "charts" in body and "errors" in body
    assert "bond" in body["errors"]        # K线抓取被桩掉 → 收进 errors，绝不 500
    r2 = client.get("/api/quad?code=118062&period=15", headers=h)
    assert r2.status_code == 200 and r2.json() == body   # 二连击命中响应缓存


def test_favorites_get_put_roundtrip():
    """自选清单契约（2026-11-17 服务端持久化）：GET 空态、PUT 整表替换可读回、
    非法入参错误形状统一、代码白名单去重补零。"""
    # GET 空态（conftest 每用例清空 trade_config，天然隔离）
    r = client.get("/api/favorites")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "codes": []}
    # PUT 合法清单（含待补零代码）→ 读回 6 位补零
    r2 = client.put("/api/favorites", json={"codes": ["118062", "12345", "110059"]})
    assert r2.status_code == 200 and r2.json()["ok"] is True
    assert client.get("/api/favorites").json()["codes"] == ["118062", "012345", "110059"]
    # 非法：codes 非数组 → 400；坏代码（字母/长度错）静默剔除；重复去重
    r3 = client.put("/api/favorites", json={"codes": "118062"})
    assert r3.status_code == 400 and r3.json()["ok"] is False
    r4 = client.put("/api/favorites", json={"codes": ["118062", "abc", "118062"]})
    assert r4.status_code == 200
    assert client.get("/api/favorites").json()["codes"] == ["118062"]
    # 收尾清空，不影响其他用例
    client.put("/api/favorites", json={"codes": []})
    assert client.get("/api/favorites").json()["codes"] == []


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


def test_alerts_history_shape_and_validation():
    """预警历史端点（K 线叠加数据源）：合法 code 返回 {ok,items}；非法 code 400。"""
    h = _auth()
    r = client.get("/api/alerts/history?code=118062", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and isinstance(body["items"], list)
    r2 = client.get("/api/alerts/history?code=abc", headers=h)
    assert r2.status_code == 400
    assert r2.json()["ok"] is False


# 全部纯读（无副作用、不触网/毫秒级）GET 端点：统一断言 200 + JSON 对象/数组形状。
# 覆盖计划验证方案要求的端点存在性检查；触网/触发 GUI 的端点由各专项测试覆盖。
_READ_GETS = [
    "/api/t0/status",
    "/api/trade/status",
    "/api/trade/orders",
    "/api/em/positions",
    "/api/em/account",
    "/api/em/orders",
    "/api/em/deals",
    "/api/em/sync-log",
    "/api/ops/alerts",
    "/api/client/hotkeys",
    "/api/strategies",
]


@pytest.mark.parametrize("path", _READ_GETS)
def test_read_endpoints_shape(path):
    """只读端点契约：鉴权后 200，且返回 JSON 对象或数组（错误形状必须带 ok/error）。"""
    h = _auth()
    r = client.get(path, headers=h)
    assert r.status_code == 200, f"{path} -> {r.status_code}"
    body = r.json()
    assert isinstance(body, (dict, list))
    if isinstance(body, dict) and body.get("ok") is False:
        assert "error" in body, f"{path} 错误响应缺 error 字段"


def _pagination_fixture_frame(start, count, column):
    stamps = pd.date_range(start, periods=count, freq="5min" if column == "datetime" else "B")
    frame = pd.DataFrame({
        column: stamps,
        "open": [100.0] * count, "high": [101.0] * count,
        "low": [99.0] * count, "close": [100.5] * count,
        "volume": [10.0] * count,
    })
    if column == "datetime":
        frame["date"] = frame[column].dt.normalize()
    return frame


def _stub_chart_payload(monkeypatch, quotes_module):
    def payload(frame, **kwargs):
        count = len(frame)
        return {
            "times": list(range(count)), "timestamps": list(range(count)),
            "ohlc": [[100.0, 101.0, 99.0, 100.5] for _ in range(count)],
            "volume": [10.0] * count, "rsi": [50.0] * count, "vwap": [100.0] * count,
            "macd": {"dif": [0.0] * count, "dea": [0.0] * count, "hist": [0.0] * count},
            "kdj": {"k": [50.0] * count, "d": [50.0] * count, "j": [50.0] * count},
            "ma": {"ma5": [100.0] * count, "ma10": [100.0] * count, "ma20": [100.0] * count},
            "marks": [{"i": i, "type": "test", "text": "x"} for i in range(count)],
        }
    monkeypatch.setattr(quotes_module, "chart_payload", payload)


@pytest.mark.parametrize("kind,code", [("stock", "600000"), ("sh", "000001"), ("cyb", "399006")])
@pytest.mark.parametrize("period", ["1", "5", "15", "30", "60", "daily", "weekly"])
def test_stock_index_history_api_excludes_indicator_warmup_from_page(monkeypatch, kind, code, period):
    """正股/指数历史接口各周期返回有限页，指标预热Bar不得泄漏到页面。"""
    from server.routers import quotes as q
    from stock_analysis import bonds, data

    _stub_chart_payload(monkeypatch, q)
    column = "date" if period in ("daily", "weekly") else "datetime"
    page = _pagination_fixture_frame("2026-11-02" if column == "date" else "2026-11-27 10:00", 100, column)
    warmup = _pagination_fixture_frame("2026-10-20" if column == "date" else "2026-11-27 08:00", 2, column)
    calls = []

    def loader(symbol, selected_period, before=None, limit=500):
        calls.append((symbol, selected_period, limit))
        return (warmup.copy(), False) if limit == 60 else (page.copy(), True)

    if kind == "stock":
        monkeypatch.setattr(data, "fetch_stock_kline_page", loader)
    else:
        monkeypatch.setattr(bonds, "fetch_index_kline_page", loader)

    response = client.get(
        f"/api/chart/{kind}/{code}/kline/history?period={period}&limit=100",
        headers=_auth(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 100 and body["has_more"] is True
    assert body["warmup_bars"] == 2
    assert len(body["chart"]["times"]) == 100
    assert body["chart"]["times"][0] == 2
    assert len(calls) == 2


@pytest.mark.parametrize("period", ["1", "5", "15", "30", "60", "daily", "weekly"])
def test_bond_history_api_excludes_indicator_warmup_from_page(monkeypatch, period):
    """转债历史接口所有周期只返回请求页；预热数据只参与指标计算。"""
    from server.routers import quotes as q
    from stock_analysis import bonds

    _stub_chart_payload(monkeypatch, q)
    column = "date" if period in ("daily", "weekly") else "datetime"
    page = _pagination_fixture_frame("2026-11-02" if column == "date" else "2026-11-27 10:00", 100, column)
    warmup = _pagination_fixture_frame("2026-10-20" if column == "date" else "2026-11-27 08:00", 2, column)
    calls = []

    def loader(code, selected_period, before=None, limit=500):
        calls.append((code, selected_period, limit))
        return (warmup.copy(), False) if limit == 60 else (page.copy(), True)

    monkeypatch.setattr(bonds, "fetch_bond_kline_page", loader)
    response = client.get(
        f"/api/bond/118062/kline/history?period={period}&limit=100",
        headers=_auth(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 100 and body["has_more"] is True
    assert body["warmup_bars"] == 2
    assert len(body["bars"]) == 100
    assert len(body["chart"]["times"]) == 100
    assert body["chart"]["times"][0] == 2
    assert len(calls) == 2



def test_strategy_validation_paper_routes_registered():
    """历史回归、实时模拟方法账户、日报和智能监控池API均由FastAPI主应用注册。"""
    paths = {route.path for route in app.routes}
    expected = {
        "/api/strategy/fusion/paper/watchlist",
        "/api/strategy/fusion/paper/watchlist/auto-select",
        "/api/strategy/fusion/paper/methods",
        "/api/strategy/fusion/paper/accounts",
        "/api/strategy/fusion/paper/reports/daily",
        "/api/strategy/fusion/paper/reports/daily/generate",
        "/api/strategy/fusion/paper/reports/history",
        "/api/strategy/fusion/paper/parity",
    }
    assert expected.issubset(paths)



def test_paper_workspace_api_contract_shapes():
    """真实FastAPI路由联调：监控池、操盘手法、账户和日报接口均返回结构化响应。"""
    h = _auth()
    for path in (
        "/api/strategy/fusion/paper/watchlist",
        "/api/strategy/fusion/paper/methods",
        "/api/strategy/fusion/paper/accounts",
        "/api/strategy/fusion/paper/reports/daily",
        "/api/strategy/fusion/paper/reports/history?limit=5",
    ):
        response = client.get(path, headers=h)
        assert response.status_code == 200, (path, response.text)
        assert isinstance(response.json(), dict)
    selected = client.post("/api/strategy/fusion/paper/watchlist/auto-select", json={}, headers=h)
    assert selected.status_code == 200
    assert "selected" in selected.json() and "candidates" in selected.json()

def test_paper_preflight_and_order_trace_contracts(monkeypatch):
    from server.routers import backtest

    gate = {"available": False, "buy_environment": False, "risk_off": True,
            "reason": "市场风险关闭"}
    preflight = {
        "engine_can_run": True, "entry_allowed": False,
        "mode": "position_monitor_only", "checks": [
            {"key": "growth_index_entry_gate", "label": "创业板15分钟开仓环境",
             "passed": False, "blocking_for_entry": True, "reason": "市场风险关闭",
             "evidence": gate},
        ], "blocking_reasons": ["市场风险关闭"], "checked_at": "2026-12-03T10:00:00+08:00",
    }
    monkeypatch.setattr(backtest.fusion_paper_engine.paper_engine, "status",
                        lambda: {"running": False})
    monkeypatch.setattr(backtest.fusion_paper_engine, "growth_index_market_gate",
                        lambda: gate)
    monkeypatch.setattr(backtest.fusion_paper_engine, "get_paper_preflight",
                        lambda market_gate: preflight)
    monkeypatch.setattr(backtest.fusion_live, "get_paper_order_trace",
                        lambda order_id: {"order": {"order_id": order_id},
                                          "lifecycle_events": [], "fills": [],
                                          "no_fills": [], "audit_complete": True})
    monkeypatch.setattr(backtest.fusion_live, "cancel_paper_order",
                        lambda order_id, reason: {"order_id": order_id,
                                                  "status": "cancelled", "reason": reason})
    headers = _auth()

    status = client.get("/api/strategy/fusion/paper/engine/status", headers=headers)
    assert status.status_code == 200
    assert status.json()["preflight"]["entry_allowed"] is False
    assert status.json()["preflight"]["mode"] == "position_monitor_only"

    trace = client.get("/api/strategy/fusion/paper/orders/order-contract/trace", headers=headers)
    assert trace.status_code == 200
    assert trace.json()["audit_complete"] is True
    assert trace.json()["order"]["order_id"] == "order-contract"

    cancelled = client.post(
        "/api/strategy/fusion/paper/orders/order-contract/cancel",
        json={"reason": "contract test"}, headers=headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

def test_rolling_watchlist_review_api_contract(monkeypatch):
    from server.routers import paper_watchlist as watchlist_router
    monkeypatch.setattr(
        watchlist_router.paper_watchlist, "review_watchlist_history",
        lambda limit, candidate_limit: {
            "requested_run_limit": limit,
            "rule_versions": [{"rule_version": "score-v3", "run_count": 3,
                               "selected_sample_count": 30, "rejected_sample_count": 30,
                               "minimum_samples_met": True}],
            "note": "observational review",
        },
    )
    response = client.get(
        "/api/strategy/fusion/paper/watchlist/history/review?limit=20&candidate_limit=30",
        headers=_auth(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["requested_run_limit"] == 20
    assert body["rule_versions"][0]["rule_version"] == "score-v3"






def test_strategy_run_execution_audit_endpoint_shape(monkeypatch):
    from stock_analysis import strategy_run_execution

    monkeypatch.setattr(strategy_run_execution, "audit_market_data", lambda run_id: {
        "run_id": run_id, "universe_count": 10, "ready_count": 10,
        "blocked_count": 0, "market_data_ready": True, "items": [], "paper_only": True,
    })
    response = client.get(
        "/api/strategy/runs/run-contract/execution-audit", headers=_auth())
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["market_data_ready"] is True
    assert body["universe_count"] == 10
