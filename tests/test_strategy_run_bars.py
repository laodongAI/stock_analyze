from datetime import datetime
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from stock_analysis import data, store, strategy_run_bars
# 2026-12-12 修复：data.py 里 store 只在函数内局部导入，模块属性 data.store
# 不存在；strategy_run_bars 实现走 store.is_trading_day 模块属性查找，
# 直接 patch store 模块即可生效。


def _row(ts, value=100):
    return {"dt": ts.isoformat(), "open": value, "high": value + 1,
            "low": value - 1, "close": value + 0.5, "volume": 10}


def test_aggregate_30m_uses_session_grid_and_excludes_incomplete(monkeypatch):
    # 补全上述修复：patch 目标改为共享的 store 模块（data.store 属性不存在）
    monkeypatch.setattr(store, "is_trading_day", lambda day: True)
    day = datetime(2026, 12, 8)
    timestamps = [x.to_pydatetime().replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                  for x in data.bar_grid(day, 5)]
    rows = [_row(ts, 100 + i) for i, ts in enumerate(timestamps)]
    # Remove one constituent from the first morning 30m candle.
    rows = [row for row in rows if row["dt"] != timestamps[2].isoformat()]
    now = datetime(2026, 12, 8, 15, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = strategy_run_bars.aggregate_30m(rows, now=now)
    assert result["complete_count"] == 7
    assert result["incomplete_count"] == 1
    assert result["bars_30m"][0]["bar_end"].endswith("10:30:00+08:00")
    assert result["bars_30m"][0]["source_count"] == 6
    assert all(bar["complete"] for bar in result["bars_30m"])


def test_aggregate_30m_does_not_join_lunch_break(monkeypatch):
    # 补全上述修复：patch 目标改为共享的 store 模块（data.store 属性不存在）
    monkeypatch.setattr(store, "is_trading_day", lambda day: True)
    day = datetime(2026, 12, 8)
    timestamps = [x.to_pydatetime().replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                  for x in data.bar_grid(day, 5)]
    rows = [_row(ts) for ts in timestamps]
    now = datetime(2026, 12, 8, 15, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = strategy_run_bars.aggregate_30m(rows, now=now)
    ends = [bar["bar_end"] for bar in result["bars_30m"]]
    assert len(ends) == 8
    assert any("11:30:00" in value for value in ends)
    assert any("13:30:00" in value for value in ends)
    assert not any("12:" in value for value in ends)


def test_aggregate_30m_does_not_publish_unclosed_bar():
    rows = [_row(datetime(2026, 12, 8, 14, 5, tzinfo=ZoneInfo("Asia/Shanghai")))]
    now = datetime(2026, 12, 8, 14, 6, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = strategy_run_bars.aggregate_30m(rows, now=now)
    assert result["complete_count"] == 0
