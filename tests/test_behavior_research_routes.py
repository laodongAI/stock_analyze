# -*- coding: utf-8 -*-
"""行为规律研究 API 路由注册回归测试。"""
from server.app import app


def test_behavior_research_endpoints_are_mounted():
    """前端依赖的规律研究接口必须挂载到实际 FastAPI app。"""
    mounted = {
        (method, route.path)
        for route in app.routes
        if hasattr(route, "methods")
        for method in route.methods
    }
    expected = {
        ("GET", "/api/behavior/research/status"),
        ("GET", "/api/behavior/research/candidates"),
        ("POST", "/api/behavior/research/start"),
        ("POST", "/api/behavior/research/scan"),
        ("POST", "/api/behavior/research/validate"),
        ("POST", "/api/strategy/fusion/run"),
        ("GET", "/api/strategy/fusion/definitions"),
        ("GET", "/api/strategy/fusion/definitions/{strategy_id}"),
        ("POST", "/api/strategy/fusion/save"),
        ("POST", "/api/strategy/fusion/portfolio/run"),
        ("POST", "/api/strategy/fusion/walk-forward"),
        ("POST", "/api/strategy/fusion/regime-matrix"),
        ("POST", "/api/strategy/fusion/live/evaluate"),
        ("GET", "/api/strategy/fusion/live/selection"),
        ("POST", "/api/strategy/fusion/paper/order"),
        ("POST", "/api/strategy/fusion/paper/order/fill"),
        ("POST", "/api/strategy/fusion/paper/position/open"),
        ("POST", "/api/strategy/fusion/paper/position/close"),
        ("GET", "/api/strategy/fusion/paper/positions"),
        ("POST", "/api/strategy/fusion/live/approval"),
        ("POST", "/api/strategy/fusion/paper/event"),
        ("GET", "/api/strategy/fusion/paper/summary"),
        ("POST", "/api/strategy/fusion/paper/compare"),

        ("POST", "/api/strategy/fusion/ablation"),
        ("POST", "/api/strategy/fusion/market-regimes"),
        ("POST", "/api/strategy/fusion/cost-stress"),
        ("GET", "/api/behavior/research/bond/{code}"),
    }
    missing = expected - mounted
    assert not missing, f"行为规律研究 API 未注册到 FastAPI app: {sorted(missing)}"


def test_behavior_research_router_paths_are_unique():
    """避免行为规律研究接口在 app 中重复注册。"""
    paths = [
        route.path for route in app.routes
        if getattr(route, "path", "").startswith("/api/behavior/research/")
    ]
    assert len(paths) == len(set(paths))
