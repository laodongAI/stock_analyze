# -*- coding: utf-8 -*-
"""转债多周期批量沉淀单测：在市过滤（退市/摘牌日剔除）与统计口径（离线，不触网）。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pandas as pd

from stock_analysis import bonds


def _make_profile_db(monkeypatch, rows: list[tuple]):
    """构造内存 bond_profile 表并接管 bonds.store 的 connect/load_universe。

    参数:
        rows: [(code, status, delist_date)] 档案行。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE bond_profile(
        code TEXT PRIMARY KEY, name TEXT, status TEXT DEFAULT 'active',
        listing_date TEXT, delist_date TEXT, expire_date TEXT, rating TEXT,
        issue_scale REAL, coupon_ir REAL, convert_price REAL,
        stock_code TEXT, stock_name TEXT, industry TEXT, updated_at TEXT)""")
    conn.executemany("INSERT INTO bond_profile(code,status,delist_date) VALUES(?,?,?)", rows)
    conn.commit()
    monkeypatch.setattr(bonds.store, "connect", lambda: conn)


def test_sync_skips_delisted_and_past_delist_date(monkeypatch):
    """status=delisted 或摘牌日已过的代码不进入抓取；返回计数正确。"""
    today = datetime.now().strftime("%Y-%m-%d")
    future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    _make_profile_db(monkeypatch, [
        ("110001", "delisted", None),        # 档案标记退市 → 剔除
        ("110002", "active", today),         # 摘牌日=今天（<=）→ 剔除
        ("110003", "active", future),        # 未到期在市 → 保留
        ("110004", "active", None),          # 无摘牌日在市 → 保留
    ])
    monkeypatch.setattr(bonds.store, "load_universe",
                        lambda: pd.DataFrame({"code": ["110001", "110002", "110003", "110004"]}))
    attempted: list[tuple] = []
    monkeypatch.setattr(bonds, "fetch_bond_minute",
                        lambda code, period: attempted.append((period, code)))
    result = bonds.sync_bond_minute_periods(periods=("15",), sleep_sec=0)
    # 只尝试在市两只 × 1 周期
    assert sorted(attempted) == [("15", "110003"), ("15", "110004")]
    assert result["skipped_delisted"] == 2
    assert result["total"] == 2 and result["synced"] == 2 and result["fail"] == 0


def test_sync_keeps_all_when_profile_unavailable(monkeypatch):
    """档案表不可读时保守不过滤（新券档案滞后不应导致全市场跳过）。"""
    def boom():
        raise RuntimeError("profile db locked")
    monkeypatch.setattr(bonds.store, "connect", boom)
    monkeypatch.setattr(bonds.store, "load_universe",
                        lambda: pd.DataFrame({"code": ["123456"]}))
    attempted: list[str] = []
    monkeypatch.setattr(bonds, "fetch_bond_minute",
                        lambda code, period: attempted.append(code))
    result = bonds.sync_bond_minute_periods(periods=("30",), sleep_sec=0)
    assert attempted == ["123456"]
    assert result["skipped_delisted"] == 0
