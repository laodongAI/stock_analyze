"""SQLite首次连接的并发结构迁移回归测试。"""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
import pytest

from stock_analysis import store


@pytest.fixture(autouse=True)
def _restore_main_thread_connection(request):
    """本模块的用例会把 DB_PATH 打到临时库并重建主线程连接。

    只还原 DB_PATH 不够：主线程会一直连着那个临时库，而其它线程（接口线程、后台任务线程）按还原后的
    DB_PATH 连另一个库，后续用例里"主线程写、线程读"互相看不见。结束时关掉临时库连接并还原原连接。
    """
    original = getattr(store._local, "conn", None)

    def restore():
        current = getattr(store._local, "conn", None)
        if current is not None and current is not original:
            current.close()
        store._local.conn = original

    request.addfinalizer(restore)
    yield


def test_concurrent_first_connections_migrate_minute_bar_once(tmp_path, monkeypatch):
    db_path = tmp_path / "store.db"
    monkeypatch.setattr(store, "DB_PATH", str(db_path))

    # 预置旧版本表结构，确保测试确实进入 ALTER TABLE 迁移路径。
    legacy = sqlite3.connect(str(db_path))
    legacy.execute("""
        CREATE TABLE minute_bar(
            asset TEXT, code TEXT, period TEXT, dt TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            PRIMARY KEY(asset, code, period, dt)
        )
    """)
    legacy.commit()
    legacy.close()

    # 每个测试线程都必须模拟真实的 thread-local 首次连接。
    barrier = threading.Barrier(12)

    def connect_and_read_columns():
        barrier.wait(timeout=5)
        conn = store._conn()
        try:
            return {
                row[1] for row in conn.execute("PRAGMA table_info(minute_bar)")
            }
        finally:
            conn.close()
            del store._local.conn

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: connect_and_read_columns(), range(12)))

    expected = {
        "volume_source", "volume_unit", "volume_mode", "volume_period"
    }
    assert all(expected.issubset(columns) for columns in results)

    # 迁移后列名唯一，且数据库可正常重开、查询。
    check = sqlite3.connect(str(db_path))
    try:
        columns = [
            row[1] for row in check.execute("PRAGMA table_info(minute_bar)")
        ]
        assert len(columns) == len(set(columns))
        assert expected.issubset(set(columns))
    finally:
        check.close()


def test_bond_profile_history_tracks_changes_and_never_backfills(tmp_path, monkeypatch):
    db_path = tmp_path / "profile-history.db"
    monkeypatch.setattr(store, "DB_PATH", str(db_path))
    if hasattr(store._local, "conn"):
        del store._local.conn
    base = {
        "code": "123456", "name": "测试转债", "status": "active",
        "listing_date": "2020-01-01", "delist_date": None,
        "expire_date": "2028-01-01", "rating": "AA",
        "issue_scale": 5.0, "coupon_ir": 1.0, "convert_price": 10.0,
        "stock_code": "600001", "stock_name": "测试正股",
    }
    store.upsert_bond_profiles([base])
    upgraded = {**base, "rating": "AAA", "status": "delisted",
                "delist_date": "2026-11-01"}
    store.upsert_bond_profiles([upgraded])
    history = store.get_bond_profile_history("123456")
    assert len(history) == 2
    assert "rating" in history[0]["change_fields"]
    assert "delist_date" in history[0]["change_fields"]
    assert store.get_bond_profile_as_of("123456", "2000-01-01") is None
    current = store.get_bond_profile_as_of("123456", "2999-01-01")
    assert current["profile"]["rating"] == "AAA"
    assert current["profile"]["historical_status"] == "delisted"
    with pytest.raises(ValueError):
        store.get_bond_profile_history("bad")


def test_bond_redemption_event_history_is_announcement_time_aware(tmp_path, monkeypatch):
    db_path = tmp_path / "bond-events.db"
    monkeypatch.setattr(store, "DB_PATH", str(db_path))
    if hasattr(store._local, "conn"):
        del store._local.conn
    event = {
        "code": "123456", "event_type": "call", "event_status": "announced",
        "announced_date": "2026-11-18", "effective_date": "2026-12-01",
        "last_trade_date": "2026-11-28", "redemption_date": "2026-12-05",
        "raw": {"notice_id": "notice-1"},
    }
    assert store.upsert_bond_profile_events([event], "eastmoney_notice") == 1
    assert store.get_bond_profile_events_as_of("123456", "2000-01-01") == []
    visible = store.get_bond_profile_events_as_of("123456", "2999-01-01")
    assert len(visible) == 1
    assert visible[0]["event_type"] == "call"
    assert visible[0]["announced_date"] == "2026-11-18"
    assert visible[0]["effective_date"] == "2026-12-01"
    with pytest.raises(ValueError):
        store.upsert_bond_profile_events([{**event, "event_type": "unknown"}], "test")
