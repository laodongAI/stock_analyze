"""SQLite首次连接的并发结构迁移回归测试。"""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading

from stock_analysis import store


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
