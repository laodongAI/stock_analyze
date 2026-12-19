# -*- coding: utf-8 -*-
"""全市场行情 10 秒同步单测（用户 2026-11-17）。

覆盖：market_tick 追加/同秒幂等/保留期清理/按时间戳读取、
sync_once 的 force 抓取与降级副本跳过、chart_tail 的 ma/vwap 末值口径。
全部离线（打桩 fetch_comparison），绝不碰真实数据源。
"""
from datetime import datetime, timedelta

import pandas as pd

from stock_analysis import market_sync, store


def _fake_comp(rows: int = 3, first: int = 0) -> pd.DataFrame:
    """与 fetch_comparison 同构的全市场比价表（离线造数；first 错开各用例的代码段）。"""
    return pd.DataFrame({
        "code": [f"1{first + i:05d}" for i in range(rows)],
        "name": [f"测试{i:02d}" for i in range(rows)],
        "price": [100.0 + i for i in range(rows)],
        "chg_pct": [1.0, -2.0, 0.0][:rows] + [0.0] * max(0, rows - 3),
        "open": [99.0] * rows, "high": [101.0] * rows, "low": [98.0] * rows,
        "volume": [1000.0] * rows, "amount": [100000.0] * rows,
        "premium": [10.0] * rows, "convert_value": [90.0] * rows,
        "convert_price": [1.0] * rows,
        "stock_code": ["600000"] * rows, "stock_price": [10.0] * rows,
        "stock_chg": [2.0] * rows,
    })


def test_append_market_tick_and_read_back():
    assert store.append_market_tick(_fake_comp()) == 3
    out = store.load_market_ticks("100001")
    assert len(out) == 1
    assert out.iloc[0]["price"] == 101.0
    assert out.iloc[0]["premium"] == 10.0
    assert out.iloc[0]["ts"]                     # 同步时间戳必须落库


def test_append_market_tick_idempotent_same_second(monkeypatch):
    class _Frozen:
        @staticmethod
        def now():
            return datetime(2026, 11, 17, 10, 0, 0)

    monkeypatch.setattr(store, "datetime", _Frozen)
    store.append_market_tick(_fake_comp(first=10))
    store.append_market_tick(_fake_comp(2, first=10))   # 同秒第二轮：REPLACE 不涨行数
    n = store.connect().execute(
        "SELECT COUNT(*) FROM market_tick WHERE code LIKE '10001%'").fetchone()[0]
    assert n == 3


def test_prune_market_tick_keeps_retention_window():
    old = (datetime.now() - timedelta(days=store.TICK_RETAIN_DAYS + 20)).strftime(
        "%Y-%m-%d %H:%M:%S")
    fresh = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
    with store.connect() as c:
        c.execute("INSERT INTO market_tick(ts,code,price) VALUES (?,'199999',1.0)", (old,))
        c.execute("INSERT INTO market_tick(ts,code,price) VALUES (?,'188888',2.0)", (fresh,))
    deleted = store.prune_market_tick()
    assert deleted >= 1
    c = store.connect()
    assert c.execute("SELECT COUNT(*) FROM market_tick WHERE code='199999'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM market_tick WHERE code='188888'").fetchone()[0] == 1


def test_sync_once_forces_fetch_and_persists_state(monkeypatch):
    seen = {}

    def fake_fetch(force=False):
        seen["force"] = force
        return _fake_comp()

    monkeypatch.setattr(market_sync, "fetch_comparison", fake_fetch)
    monkeypatch.setattr(market_sync, "comparison_last_ok_age", lambda: 1.0)   # 新鲜
    n = market_sync.market_sync.sync_once()
    assert n == 3
    assert seen["force"] is True                # 同步线程必须绕过 TTL 真实抓取
    st = store.load_sync_state("market_tick")
    assert st and st["last_rows"] == 3 and st["total_rows"] >= 3
    assert store.tick_status()["tick_last_ts"] == st["last_ts"]


def test_sync_once_skips_stale_fallback_copy(monkeypatch):
    with store.connect() as c:                  # 清掉前序用例写的状态，断言才独立
        c.execute("DELETE FROM sync_state WHERE name='market_tick'")
    monkeypatch.setattr(market_sync, "fetch_comparison",
                        lambda force=False: _fake_comp(first=30))
    monkeypatch.setattr(market_sync, "comparison_last_ok_age", lambda: 120.0)  # 降级副本
    assert market_sync.market_sync.sync_once() == 0
    # 降级副本不追加、不更新状态（避免旧数据以新时间戳反复落库）
    st = store.load_sync_state("market_tick")
    assert st is None


def test_chart_tail_ma_and_vwap_match_payload_convention():
    from server.helpers import chart_tail
    # 两日 5 分钟线：6 根（前 3 根昨日、后 3 根今日），量价可手算
    base = datetime(2026, 11, 16, 9, 35)
    dts = [base + timedelta(minutes=5 * i) for i in range(3)] + \
          [datetime(2026, 11, 17, 9, 35) + timedelta(minutes=5 * i) for i in range(3)]
    df = pd.DataFrame({
        "datetime": pd.to_datetime(dts),
        "date": pd.to_datetime(dts).normalize(),
        "open": [10.0] * 6, "close": [10.0, 11.0, 12.0, 20.0, 21.0, 22.0],
        "high": [10.5] * 6, "low": [9.5] * 6, "volume": [100.0] * 6,
    })
    tail = chart_tail(df)
    assert tail["time"] == "11-17 09:45"
    assert tail["ma5"] == round((11.0 + 12.0 + 20.0 + 21.0 + 22.0) / 5, 4)  # 尾部5根均值
    # VWAP=当日累计 close*vol / vol = (20+21+22)/3
    assert tail["vwap"] == round(63.0 / 3, 4)
    assert tail["kdj_last"] and len(tail["kdj_last"]) == 3



def test_quote_interval_validate_and_roundtrip(monkeypatch):
    """需求3：行情周期仅支持 10/20/30；设置后 get 读回一致，非法值抛 ValueError。"""
    monkeypatch.setattr(market_sync.market_sync, "_wake_event",
                        __import__("threading").Event())   # 隔离单例唤醒信号
    import pytest
    with pytest.raises(ValueError):
        market_sync.set_quote_interval(15)                 # 非法档位
    market_sync.set_quote_interval(20)
    assert market_sync.get_quote_interval() == 20
    market_sync.set_quote_interval(10)                     # 复原默认
    assert market_sync.get_quote_interval() == 10


def test_market_sync_thread_can_stop_and_restart(monkeypatch):
    monkeypatch.setattr(market_sync, "is_trading_time", lambda: False)
    monkeypatch.setattr(market_sync.store, "load_sync_state", lambda name: None)
    monkeypatch.setattr(market_sync, "IDLE_INTERVAL", 60)
    monkeypatch.setattr(market_sync, "is_trading_day", lambda day: False)
    monkeypatch.setattr(market_sync.store, "prune_market_tick", lambda: 0)
    service = market_sync.MarketTickSync()
    assert service.start() is True
    assert service.start() is False
    assert service.stop(timeout=2) is True
    assert service._thread is None
    assert service.start() is True
    assert service.stop(timeout=2) is True


def test_close_catchup_checks_persisted_tick_and_rejects_cached_quotes(monkeypatch):
    sync = market_sync.MarketTickSync()
    today = datetime.now().strftime("%Y-%m-%d")
    health = {"latest_ts": today + " 14:59:59"}
    monkeypatch.setattr(store, "market_tick_health", lambda: health)
    monkeypatch.setattr(store, "snapshot_age", lambda _: 1)
    fetched, saved = [], []
    monkeypatch.setattr(market_sync, "fetch_comparison", lambda force: fetched.append(force) or _fake_comp())
    monkeypatch.setattr(sync, "_persist_tick", lambda df: saved.append(len(df)) or len(df))
    monkeypatch.setattr(market_sync, "comparison_last_ok_age", lambda: 10)
    assert not sync._catchup_close_tick()
    assert saved == []
    monkeypatch.setattr(market_sync, "comparison_last_ok_age", lambda: 0)
    assert sync._catchup_close_tick()
    health["latest_ts"] = today + " 15:00:00"
    assert sync._catchup_close_tick()
    assert fetched == [True, True] and saved == [3]
