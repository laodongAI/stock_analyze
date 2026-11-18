"""转债档案检索测试：覆盖历史退市档案、正股搜索和当前 universe 兜底。"""
from stock_analysis import store


def _profile(code, name, status, stock_code, stock_name):
    return {
        "code": code, "name": name, "status": status,
        "listing_date": "2020-01-01", "delist_date": "2025-01-01" if status == "delisted" else None,
        "expire_date": "2026-12-31", "rating": "AA", "issue_scale": 5.0,
        "coupon_ir": 1.0, "convert_price": 100.0,
        "stock_code": stock_code, "stock_name": stock_name,
    }


def test_search_bond_profiles_includes_delisted_and_searches_issuer():
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
    store.upsert_bond_profiles([
        _profile("110001", "测试在市转债", "active", "600001", "测试股份"),
        _profile("110002", "历史退市转债", "delisted", "600002", "历史科技"),
    ])

    active = store.search_bond_profiles(status="active")
    delisted = store.search_bond_profiles(status="delisted")
    issuer = store.search_bond_profiles(q="历史科技", status="all")

    assert [row["code"] for row in active["rows"]] == ["110001"]
    assert [row["code"] for row in delisted["rows"]] == ["110002"]
    assert [row["code"] for row in issuer["rows"]] == ["110002"]


def test_search_bond_profiles_falls_back_to_current_universe():
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
        conn.execute(
            "INSERT INTO universe(code,name,stock_code,stock_name,industry,convert_price,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("123456", "仅行情清单转债", "300001", "行情正股", "电子", 88.0, "2026-11-19"),
        )

    result = store.search_bond_profiles(q="123456")
    assert result["total"] == 1
    assert result["rows"][0]["code"] == "123456"
    assert result["rows"][0]["status"] == "active"


def test_search_bond_profiles_paginates_and_validates_status():
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
    store.upsert_bond_profiles([
        _profile("110001", "转债一", "active", "600001", "正股一"),
        _profile("110002", "转债二", "active", "600002", "正股二"),
        _profile("110003", "转债三", "active", "600003", "正股三"),
    ])

    page = store.search_bond_profiles(status="all", page=2, page_size=2)
    assert page["total"] == 3
    assert len(page["rows"]) == 1
    try:
        store.search_bond_profiles(status="unknown")
    except ValueError as exc:
        assert "状态" in str(exc)
    else:
        raise AssertionError("非法状态应被拒绝")
