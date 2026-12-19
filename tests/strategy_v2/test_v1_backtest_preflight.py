from __future__ import annotations

from datetime import datetime, timezone
import sqlite3

import pytest

from backend.strategy_v2.infrastructure.v1_backtest_preflight import V1BacktestDataPreflight


def _range():
    return (
        datetime(2026, 3, 1, tzinfo=timezone.utc),
        datetime(2026, 3, 2, tzinfo=timezone.utc),
    )


def test_preflight_reports_missing_market_tick_and_history_without_mutating_db(tmp_path):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE minute_bar(asset TEXT, code TEXT, period TEXT, dt TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL);
        """)
        db.execute("INSERT INTO minute_bar VALUES('bond','123001','5','2026-03-01 09:30:00',100,101,99,100,1000)")
    before = path.stat().st_size
    start, end = _range()
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    codes = {item["code"] for item in result["blockers"]}
    assert result["ready"] is False
    assert "TABLE_MISSING:market_tick" in codes
    assert "TABLE_MISSING:bond_profile_history" in codes
    assert "TABLE_MISSING:bond_profile_event_history" in codes
    assert path.stat().st_size == before


def test_preflight_rejects_naive_or_reversed_time_range(tmp_path):
    preflight = V1BacktestDataPreflight(str(tmp_path / "missing.db"))
    start, end = _range()
    with pytest.raises(ValueError, match="时区"):
        preflight.inspect(code="123001", timeframe="5m",
                          start=datetime(2026, 3, 1), end=end)
    with pytest.raises(ValueError, match="早于"):
        preflight.inspect(code="123001", timeframe="5m", start=end, end=start)


def test_preflight_is_not_ready_when_requested_symbol_has_no_bar_coverage(tmp_path):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE minute_bar(asset TEXT, code TEXT, period TEXT, dt TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT);
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT,
            profile_json TEXT, fingerprint TEXT);
        CREATE TABLE bond_profile_event_history(
            id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
            announced_date TEXT, effective_date TEXT, last_trade_date TEXT, redemption_date TEXT,
            observed_at TEXT, source TEXT, raw_json TEXT);
        CREATE TABLE market_tick(code TEXT, ts TEXT, price REAL, amount REAL, premium REAL,
            stock_code TEXT, stock_price REAL, stock_chg REAL, trading_status TEXT,
            market_phase TEXT, best_bid REAL, best_ask REAL);
        """)
    start, end = _range()
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    assert result["ready"] is False
    assert any(item["code"] == "NO_WINDOW_DATA:minute_bar" for item in result["blockers"])
    assert any(item["code"] == "STOCK_MAPPING_UNRESOLVED" for item in result["blockers"])

def test_daily_preflight_does_not_require_intraday_table(tmp_path):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE bond_profile_history(id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, profile_json TEXT, fingerprint TEXT);
        CREATE TABLE bond_profile_event_history(id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
            announced_date TEXT, effective_date TEXT, last_trade_date TEXT, redemption_date TEXT,
            observed_at TEXT, source TEXT, raw_json TEXT);
        CREATE TABLE market_tick(ts TEXT, code TEXT, price REAL, amount REAL, premium REAL, stock_code TEXT,
            stock_price REAL, stock_chg REAL, trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL);
        INSERT INTO daily_bar VALUES('bond','123001','2026-03-01',100,101,99,100,1000);
        INSERT INTO daily_bar VALUES('stock','123000','2026-03-01',10,11,9,10.5,10000);
        INSERT INTO bond_profile_history VALUES(1,'123001','2026-02-28 15:00:00','{}','profile-v1');
        INSERT INTO bond_profile_event_history VALUES(1,'123001','redemption','未触发',NULL,NULL,NULL,NULL,
            '2026-02-28 15:00:00','test','{}');
        INSERT INTO market_tick VALUES('2026-03-01 09:30:00','123001',100,100000,0,'123000',10,0,
            '正常','continuous',99.9,100.1);
        """)
    start, end = _range()
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="1d", start=start, end=end)
    assert result["ready"] is False
    assert "minute_bar" not in result["tables"]
    assert any(item["code"] == "DAILY_EXECUTION_CONSTRAINTS_UNAVAILABLE"
               for item in result["blockers"])


def test_preflight_rejects_profile_history_first_observed_after_window_start(tmp_path):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE minute_bar(asset TEXT, code TEXT, period TEXT, dt TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT);
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE bond_profile_history(id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, profile_json TEXT, fingerprint TEXT);
        CREATE TABLE bond_profile_event_history(id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
            announced_date TEXT, effective_date TEXT, last_trade_date TEXT, redemption_date TEXT,
            observed_at TEXT, source TEXT, raw_json TEXT);
        CREATE TABLE market_tick(ts TEXT, code TEXT, price REAL, amount REAL, premium REAL, stock_code TEXT,
            stock_price REAL, stock_chg REAL, trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL);
        INSERT INTO minute_bar VALUES('bond','123001','5','2026-03-01 09:30:00',100,101,99,100,1000,
            'unknown','手','per_bar','5');
        INSERT INTO daily_bar VALUES('bond','123001','2026-03-01',100,101,99,100,1000);
        INSERT INTO bond_profile_history VALUES(1,'123001','2026-03-01 09:00:00','{}','late-profile');
        INSERT INTO bond_profile_event_history VALUES(1,'123001','redemption','未触发',NULL,NULL,NULL,NULL,
            '2026-03-01 09:00:00','test','{}');
        INSERT INTO market_tick VALUES('2026-03-01 09:30:00','123001',100,100000,0,'123000',10,0,
            '正常','continuous',99.9,100.1);
        """)
    start, end = _range()
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    codes = {item["code"] for item in result["blockers"]}
    assert "NO_ASOF_HISTORY:bond_profile_history" in codes
    assert "NO_ASOF_HISTORY:bond_profile_event_history" in codes
    assert "UNTRUSTED_BOND_VOLUME_PROVENANCE" in codes

def test_intraday_preflight_counts_bar_by_close_time_and_requires_stock_linkage(tmp_path):
    from zoneinfo import ZoneInfo

    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE minute_bar(asset TEXT, code TEXT, period TEXT, dt TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT);
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE bond_profile_history(id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, profile_json TEXT, fingerprint TEXT);
        CREATE TABLE bond_profile_event_history(id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
            announced_date TEXT, effective_date TEXT, last_trade_date TEXT, redemption_date TEXT,
            observed_at TEXT, source TEXT, raw_json TEXT);
        CREATE TABLE market_tick(ts TEXT, code TEXT, price REAL, amount REAL, premium REAL, stock_code TEXT,
            stock_price REAL, stock_chg REAL, trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL);
        INSERT INTO minute_bar VALUES('bond','123001','5','2026-03-01 09:30:00',100,101,99,100,1000,
            'eastmoney_push2his','手','per_bar','5');
        INSERT INTO minute_bar VALUES('stock','123000','5','2026-03-01 09:30:00',10,11,9,10,10000,
            'eastmoney_push2his','手','per_bar','5');
        INSERT INTO daily_bar VALUES('bond','123001','2026-02-27',99,100,98,99.5,100000);
        INSERT INTO bond_profile_history VALUES(1,'123001','2026-03-01 09:00:00','{}','profile-v1');
        INSERT INTO bond_profile_event_history VALUES(1,'123001','redemption','未触发',NULL,NULL,NULL,NULL,
            '2026-03-01 09:00:00','test','{}');
        INSERT INTO market_tick VALUES('2026-03-01 09:35:00','123001',100,100000,0,'123000',10,0,
            '正常','连续竞价',99.9,100.1);
        """)
    tz = ZoneInfo("Asia/Shanghai")
    start = datetime(2026, 3, 1, 9, 35, tzinfo=tz)
    end = datetime(2026, 3, 1, 9, 40, tzinfo=tz)
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    assert result["ready"] is True
    assert result["tables"]["minute_bar"]["rows_in_window"] == 1
    assert result["tables"]["stock_mapping"]["rows_in_window"] == 1
    assert result["tables"]["stock_bars"]["rows_in_window"] == 1
    assert result["tables"]["bond_volume_provenance"]["rows_in_window"] == 1
    assert result["tables"]["continuous_trading_ticks"]["rows_in_window"] == 1
    with sqlite3.connect(path) as db:
        db.execute("UPDATE market_tick SET trading_status=NULL,market_phase=NULL")
        db.execute("UPDATE daily_bar SET close=0")
        db.execute("""INSERT INTO market_tick(ts,code,stock_code,trading_status,market_phase)
                      VALUES('2026-03-01 09:41:00','123001','123000','正常','连续竞价')""")
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    assert not result["ready"]
    assert {"NO_WINDOW_DATA:daily_bar", "NO_CONTINUOUS_TRADING_EVIDENCE"} <= {
        item["code"] for item in result["blockers"]
    }


@pytest.mark.parametrize("table", ["bond_profile_history", "bond_profile_event_history"])
def test_preflight_blocks_malformed_historical_observation_timestamps(tmp_path, table):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE minute_bar(asset TEXT, code TEXT, period TEXT, dt TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT);
        CREATE TABLE daily_bar(asset TEXT, code TEXT, date TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE bond_profile_history(id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT,
            profile_json TEXT, fingerprint TEXT);
        CREATE TABLE bond_profile_event_history(id INTEGER PRIMARY KEY, code TEXT,
            event_type TEXT, event_status TEXT, announced_date TEXT, effective_date TEXT,
            last_trade_date TEXT, redemption_date TEXT, observed_at TEXT, source TEXT, raw_json TEXT);
        CREATE TABLE market_tick(code TEXT, ts TEXT, price REAL, amount REAL, premium REAL,
            stock_code TEXT, stock_price REAL, stock_chg REAL, trading_status TEXT,
            market_phase TEXT, best_bid REAL, best_ask REAL);
        """)
        if table == "bond_profile_history":
            db.execute(
                "INSERT INTO bond_profile_history VALUES(1,'123001','2026-03-01Tbad','{}','x')"
            )
        else:
            db.execute(
                """INSERT INTO bond_profile_event_history VALUES(
                   1,'123001','redemption','未触发',NULL,NULL,NULL,NULL,
                   '2026-03-01Tbad','test','{}')"""
            )
    start, end = _range()
    result = V1BacktestDataPreflight(str(path)).inspect(
        code="123001", timeframe="5m", start=start, end=end)
    assert result["ready"] is False
    assert f"INVALID_HISTORY_TIMESTAMP:{table}" in {
        item["code"] for item in result["blockers"]
    }

