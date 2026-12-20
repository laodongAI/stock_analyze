# -*- coding: utf-8 -*-
"""转债事件采集单测：字段提取、幂等落库与强赎风险映射（离线，不触网）。

字段名与 2026-12-14 实测东财数据中心 RPT_BOND_CB_LIST 返回列一致。
"""
from __future__ import annotations

import sqlite3

import pytest

from stock_analysis import cb_events

# 事件历史表 DDL（与 store.py 建表语句保持同构，测试用内存库）
_DDL = """
CREATE TABLE IF NOT EXISTS bond_profile_event_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL, event_type TEXT NOT NULL,
  event_status TEXT, announced_date TEXT, effective_date TEXT,
  last_trade_date TEXT, redemption_date TEXT,
  observed_at TEXT NOT NULL, source TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE(code,event_type,observed_at,source,raw_json));
"""

# 实测字段形态：已公告强赎的转债行
_ROW_REDEEM = {
    "SECURITY_CODE": "113050", "SECURITY_NAME_ABBR": "南银转债",
    "REDEEM_TYPE": "强制赎回", "IS_REDEEM": "1", "IS_SELLBACK": "0",
    "NOTICE_DATE_SH": "2026-12-01 00:00:00", "NOTICE_DATE_HS": None,
    "EXECUTE_PRICE_SH": "100.5678", "EXECUTE_PRICE_HS": None,
    "RECORD_DATE_SH": "2026-12-20 00:00:00",
    "EXECUTE_START_DATESH": "2026-12-21 00:00:00", "EXECUTE_START_DATEHS": None,
    "EXECUTE_END_DATE": "2026-12-31 00:00:00",
    "REDEEM_TRIG_PRICE": "138.6", "RESALE_TRIG_PRICE": None,
    "TRANSFER_PRICE": "8.55", "DELIST_DATE": None,
    "CEASE_DATE": "2026-12-18 00:00:00",
}
# 普通在市转债行（无任何事件）
_ROW_PLAIN = {
    "SECURITY_CODE": "127045", "SECURITY_NAME_ABBR": "测试转债",
    "REDEEM_TYPE": None, "IS_REDEEM": "0", "IS_SELLBACK": "0",
    "NOTICE_DATE_HS": "-", "NOTICE_DATE_SH": None,
    "EXECUTE_PRICE_HS": None, "EXECUTE_PRICE_SH": None,
    "RECORD_DATE_SH": None, "EXECUTE_START_DATESH": None,
    "EXECUTE_START_DATEHS": None, "EXECUTE_END_DATE": None,
    "REDEEM_TRIG_PRICE": "35.2", "RESALE_TRIG_PRICE": None,
    "TRANSFER_PRICE": "28.1", "DELIST_DATE": None, "CEASE_DATE": None,
}


@pytest.fixture
def mem_store(monkeypatch):
    """把 cb_events 使用的 store.connect 替换为内存 SQLite（含事件表）。"""
    conn = sqlite3.connect(":memory:")
    conn.executescript(_DDL)
    monkeypatch.setattr(cb_events.store, "connect", lambda: conn)
    yield conn
    conn.close()


def test_extract_events_redeem_row():
    """强赎行应提取 redeem 事件：状态按语义映射，公告日/停止交易日/赎回截止日期裁剪正确。"""
    events = cb_events.extract_events(_ROW_REDEEM)
    redeem = [e for e in events if e["event_type"] == "redeem"]
    assert len(redeem) == 1
    ev = redeem[0]
    # 有公告日 → announced（与 V1BondFeatureProvider 风险别名集对齐）
    assert ev["event_status"] == "announced"
    assert ev["announced_date"] == "2026-12-01"
    assert ev["last_trade_date"] == "2026-12-18"
    assert ev["redemption_date"] == "2026-12-31"
    # 原始数字码保留在 raw 里供追溯
    assert ev["raw"]["REDEEM_TYPE"] == "强制赎回"


def test_extract_events_status_semantics():
    """状态映射优先级：公告 > IS_REDEEM 触发 > 仅类型码 in_progress。"""
    triggered = {**_ROW_REDEEM, "NOTICE_DATE_HS": None, "NOTICE_DATE_SH": None,
                 "IS_REDEEM": "1"}
    only_type = {**_ROW_REDEEM, "NOTICE_DATE_HS": None, "NOTICE_DATE_SH": None,
                 "IS_REDEEM": "0"}
    assert cb_events.extract_events(triggered)[0]["event_status"] == "已触发"
    assert cb_events.extract_events(only_type)[0]["event_status"] == "in_progress"


def test_extract_events_plain_row_has_none():
    """在市无事件行（含 '-' 占位值）不得产生任何事件。"""
    assert cb_events.extract_events(_ROW_PLAIN) == []


def test_extract_events_delist_and_resale():
    """退市与回售行分别产生 delist / resale 事件。"""
    delist_row = {**_ROW_PLAIN, "DELIST_DATE": "2026-11-30 00:00:00"}
    resale_row = {**_ROW_PLAIN, "IS_SELLBACK": "1"}
    assert [e["event_type"] for e in cb_events.extract_events(delist_row)] == ["delist"]
    assert [e["event_type"] for e in cb_events.extract_events(resale_row)] == ["resale"]


def test_sync_events_is_fingerprint_idempotent(mem_store):
    """同一清单连续同步两轮：第二轮全部按指纹跳过，不产生重复版本。"""
    rows = [_ROW_REDEEM, _ROW_PLAIN]
    first = cb_events.sync_events(rows)
    assert first["inserted"] == 1 and first["skipped"] == 0
    second = cb_events.sync_events(rows)
    assert second["inserted"] == 0 and second["skipped"] == 1
    n = mem_store.execute("SELECT COUNT(1) FROM bond_profile_event_history").fetchone()[0]
    assert n == 1


def test_sync_events_appends_new_version_on_field_change(mem_store):
    """公告字段变化（如新增执行起始日）→ 指纹不同，追加新版本行。"""
    cb_events.sync_events([_ROW_REDEEM])
    changed = {**_ROW_REDEEM, "EXECUTE_END_DATE": "2027-01-05 00:00:00"}
    result = cb_events.sync_events([changed])
    assert result["inserted"] == 1
    n = mem_store.execute(
        "SELECT COUNT(1) FROM bond_profile_event_history WHERE code='113050'").fetchone()[0]
    assert n == 2


def test_redeem_risk_map_excludes_expired_and_delisted(mem_store, monkeypatch):
    """赎回执行截止日已过、或不在在市清单的标的都不出现在强赎风险映射。"""
    from datetime import datetime, timedelta
    import pandas as pd
    # 在市清单只含 113051/113052/113053：113054 虽有未来截止日但已退市，应被过滤
    monkeypatch.setattr(cb_events.store, "load_universe",
                        lambda: pd.DataFrame({"code": ["113051", "113052", "113053"]}))
    future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d 00:00:00")
    past = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d 00:00:00")
    live = {**_ROW_REDEEM, "EXECUTE_END_DATE": future, "SECURITY_CODE": "113051"}
    expired = {**_ROW_REDEEM, "EXECUTE_END_DATE": past, "SECURITY_CODE": "113052"}
    delisted = {**_ROW_REDEEM, "EXECUTE_END_DATE": future, "SECURITY_CODE": "113054"}
    cb_events.sync_events([live, expired, delisted])
    risk = cb_events.redeem_risk_map()
    assert "113051" in risk
    assert "113052" not in risk     # 截止日已过
    assert "113054" not in risk     # 不在在市清单
    assert risk["113051"]["status"] == "announced"


def test_sync_events_refreshes_row_when_status_semantics_change(mem_store):
    """状态映射规则升级后（数字码→announced），同指纹不同状态必须追加新版本。"""
    row = {**_ROW_REDEEM, "REDEEM_TYPE": "2"}
    first = cb_events.sync_events([row])
    assert first["inserted"] == 1
    # 模拟旧版本行状态被改写为数字码：新一轮同步 raw 相同但状态不同 → 追加
    mem_store.execute(
        "UPDATE bond_profile_event_history SET event_status='2' WHERE code='113050'")
    second = cb_events.sync_events([row])
    assert second["inserted"] == 1 and second["skipped"] == 0


def test_redeem_risk_map_stale_announcement_without_end_date(mem_store, monkeypatch):
    """无执行截止日且公告超过时间窗的老记录视为流程完结。"""
    from datetime import datetime, timedelta
    import pandas as pd
    monkeypatch.setattr(cb_events.store, "load_universe",
                        lambda: pd.DataFrame({"code": ["113055", "113056"]}))
    old = (datetime.now() - timedelta(days=cb_events.REDEEM_ANNOUNCED_WINDOW_DAYS + 10)).strftime("%Y-%m-%d 00:00:00")
    recent = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d 00:00:00")
    stale = {**_ROW_REDEEM, "SECURITY_CODE": "113055", "EXECUTE_END_DATE": None,
             "NOTICE_DATE_SH": old}
    fresh = {**_ROW_REDEEM, "SECURITY_CODE": "113056", "EXECUTE_END_DATE": None,
             "NOTICE_DATE_SH": recent}
    cb_events.sync_events([stale, fresh])
    risk = cb_events.redeem_risk_map()
    assert "113055" not in risk
    assert "113056" in risk


def test_provider_consumes_synced_events(tmp_path, monkeypatch):
    """集成验证：cb_events 写入的事件行能被 V1BondFeatureProvider 判定为强赎风险。

    这是 is_redeem_risk 特征管道打通的核心断言——事件表状态语义与
    provider 的风险别名集必须一致，否则特征恒为 invalid、风险门禁全被阻断。
    """
    import json
    from datetime import datetime, timezone

    from backend.strategy_v2.infrastructure.v1_bond_feature_provider import (
        V1BondFeatureProvider)

    db_path = str(tmp_path / "store.db")
    file_conn = sqlite3.connect(db_path)
    # provider 依赖的档案历史与行情 tick 表（与 store.py 建表同构的最小集）
    file_conn.executescript(_DDL + """
    CREATE TABLE bond_profile_history(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      code TEXT NOT NULL, observed_at TEXT NOT NULL, source TEXT NOT NULL,
      profile_json TEXT NOT NULL, change_fields_json TEXT NOT NULL DEFAULT '[]',
      fingerprint TEXT NOT NULL);
    CREATE TABLE market_tick(
      ts TEXT NOT NULL, code TEXT NOT NULL, price REAL, amount REAL,
      premium REAL, convert_value REAL, stock_code TEXT, stock_price REAL, stock_chg REAL,
      trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL,
      PRIMARY KEY(ts, code));
    """)
    now_iso = datetime.now(timezone.utc).isoformat()
    profile = {"code": "113050", "rating": "AAA", "expire_date": "2029-01-01"}
    file_conn.execute(
        "INSERT INTO bond_profile_history(code,observed_at,source,profile_json,fingerprint)"
        " VALUES(?,?,?,?,?)",
        ("113050", now_iso, "test", json.dumps(profile, ensure_ascii=False), "f" * 64))
    file_conn.execute(
        "INSERT INTO market_tick(ts,code,price,amount,premium,stock_code,stock_price,"
        "stock_chg,trading_status,market_phase,best_bid,best_ask) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (now_iso, "113050", 130.5, 2_000_000, 12.3, "600000", 8.5, 1.1,
         "交易中", "连续竞价", 130.4, 130.6))
    file_conn.commit()
    monkeypatch.setattr(cb_events.store, "connect", lambda: file_conn)
    # 先落事件，再让 provider 按文件路径只读打开同一库
    cb_events.sync_events([_ROW_REDEEM])
    provider = V1BondFeatureProvider(db_path)
    as_of = datetime.now(timezone.utc)
    features = provider.build(
        code="113050", as_of=as_of,
        bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata={
            "feature_validity": {}, "feature_units": {}, "validity": "valid",
            "warmup_complete": True, "fresh": True, "price_basis": "raw",
            "source": "test", "source_revision": "test-v1"})
    assert features["is_redeem_risk"] is True
    assert features["__meta__"]["feature_validity"]["is_redeem_risk"] is True
    file_conn.close()


def test_sellback_dates_not_interpreted_as_call_or_last_trade():
    import json
    from domains.market.bond_event_dates import split_historical_events

    row = dict(SECURITY_CODE="118064", NOTICE_DATE_SH="2026-11-25",
               NOTICE_DATE_HS="2026-12-17", EXECUTE_PRICE_HS="100.1",
               EXECUTE_START_DATEHS="2026-12-24", EXECUTE_END_DATE="2026-12-30",
               CEASE_DATE="2032-01-07")
    redeem, resale = cb_events.extract_events(row)
    assert redeem["announced_date"] == "2026-11-25" and redeem["redemption_date"] is None
    assert resale["event_type"] == "resale" and resale["effective_date"] == "2026-12-24"
    legacy = dict(event_type="redeem", source="eastmoney_cb_list_sync", raw_json=json.dumps(row),
                  last_trade_date="2032-01-07", redemption_date="2026-12-30")
    fixed, window = split_historical_events([legacy.copy()])
    assert fixed["last_trade_date"] is None and fixed["redemption_date"] is None
    assert window["sellback_end"] == "2026-12-30"
    ambiguous = dict(legacy, raw_json=json.dumps(dict(row, EXECUTE_START_DATESH="2026-12-21")))
    assert split_historical_events([ambiguous])[0]["redemption_date"] == "2026-12-30"
    assert cb_events.extract_events(dict(_ROW_PLAIN, NOTICE_DATE_HS="2026-12-17")) == []
    for end in (42, {}, "2026-02-30", "2026-12-20", None):
        invalid = dict(legacy, raw_json=json.dumps(dict(row, EXECUTE_END_DATE=end)))
        assert split_historical_events([invalid])[0]["redemption_date"] == "2026-12-30"
        assert "raw_json" in invalid
