# -*- coding: utf-8 -*-
"""可转债驱动数据范围测试：只允许当前有效转债扩展正股与板块采集范围。"""
import sqlite3
from datetime import date

from stock_analysis import data_scope


def test_effective_scope_excludes_delisted_expired_and_future_bonds(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE bond_profile(
        code TEXT, stock_code TEXT, industry TEXT, status TEXT,
        delist_date TEXT, listing_date TEXT, expire_date TEXT
    )""")
    conn.executemany("INSERT INTO bond_profile VALUES (?,?,?,?,?,?,?)", [
        ("110001", "600000", "银行", "active", None, "2020-01-01", "2027-12-31"),
        ("110002", "600000", "银行", "active", None, "2020-01-01", "2027-12-31"),
        ("110003", "000001", "计算机", "delisted", "2025-01-01", "2020-01-01", "2027-12-31"),
        ("110004", "000002", "电子", "active", None, "2020-01-01", "2025-12-31"),
        ("110005", "000003", "电子", "active", None, "2027-01-01", "2028-12-31"),
        ("110006", "000000", "未知", "active", None, "2020-01-01", "2028-12-31"),
    ])
    monkeypatch.setattr(data_scope.store, "connect", lambda: conn)

    scope = data_scope.effective_bond_stock_scope(date(2026, 11, 28))

    assert scope["bond_codes"] == ["110001", "110002", "110006"]
    assert scope["unmapped_bond_codes"] == ["110006"]
    assert scope["unmapped_bond_count"] == 1
    assert scope["stock_codes"] == ["600000"]
    assert scope["stock_industries"] == {"600000": "银行"}
    assert scope["bond_count"] == 2
    assert scope["stock_count"] == 1


def test_sector_scope_is_derived_only_from_active_underlyings(monkeypatch):
    monkeypatch.setattr(data_scope, "effective_bond_stock_scope", lambda as_of=None: {
        "as_of": "2026-11-28", "source": "bond_profile",
        "bond_count": 3, "stock_count": 2,
        "stock_codes": ["600000", "000001"],
        "stock_industries": {"600000": "银行", "000001": "计算机"},
    })

    scope = data_scope.effective_sector_scope()

    assert scope["sector_names"] == ["计算机", "银行"]
    assert scope["sector_count"] == 2


def test_industry_sync_queries_only_current_underlying_stocks(monkeypatch, tmp_path):
    from stock_analysis import bonds

    monkeypatch.setattr(data_scope, "effective_bond_stock_scope", lambda as_of=None: {
        "as_of": "2026-11-28", "source": "bond_profile",
        "bond_codes": ["110001", "110002"], "stock_codes": ["600000", "000001"],
        "stock_industries": {}, "bond_count": 2, "stock_count": 2,
    })
    cache_file = tmp_path / "stock_industry.json"
    cache_file.write_text('{"600000":"银行","300001":"旧全市场缓存"}', encoding="utf-8")
    monkeypatch.setattr(bonds, "_INDUSTRY_FILE", str(cache_file))
    queried = []
    monkeypatch.setattr(bonds, "fetch_stock_industry",
                        lambda code: queried.append(code) or {"000001": "计算机", "600000": "银行"}[code])
    persisted = []
    monkeypatch.setattr(bonds.store, "upsert_industry_bulk",
                        lambda mapping: persisted.append(dict(mapping)))

    changed = bonds.sync_stock_industries()

    assert queried == ["000001"]
    assert changed == 1
    assert persisted == [{"000001": "计算机", "600000": "银行"}]
    import json
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved == {"000001": "计算机", "600000": "银行"}
