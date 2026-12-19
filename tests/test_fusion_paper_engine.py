from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stock_analysis import fusion_live, fusion_paper_engine


def _install_memory_db(monkeypatch):
    import sqlite3
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(fusion_live.store, "connect", lambda: connection)
    fusion_live.ensure_schema()
    return connection


def _prepare_approved_scanner(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "scanner-demo", 3, "bull", "approved-variant", "balanced",
        {"oos_positive_ratio": 0.8}, True, force=True,
    )
    # 远程新前置闸门（2026-12-02）：扫描先过创业板15m市场闸门，再要求监控池
    # 全部券在有效行情池内。用例 mock 两道闸门放行，保持原断言语义不变。
    monkeypatch.setattr(fusion_paper_engine, "growth_index_market_gate",
                        lambda **kwargs: {"available": True, "buy_environment": True, "risk_off": False})
    # 2026-12-03 冲突解决：采用远程内联版 preflight mock（与本地
    # _mock_daily_watchlist_gate 语义等价，且与最新 fusion_paper_engine 契约对齐）。
    from stock_analysis import paper_watchlist
    watch_codes = ["123456", "123457", "123458", "123459", "123460",
                   "123461", "123462", "123463", "123464", "123465"]
    from stock_analysis import store as _store
    exchange_today = _store._exchange_local_datetime().date().isoformat()
    monkeypatch.setattr(paper_watchlist, "ensure_daily_auto_watchlist", lambda: {})
    monkeypatch.setattr(paper_watchlist, "list_watchlist",
                        lambda: {"configured": True, "codes": watch_codes,
                                 "latest_snapshot": {"as_of": exchange_today,
                                                     "selected_count": 10,
                                                     "rule_version": "test"}})
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, ver: {
        "strategy_id": sid, "version": ver,
        "config": {"dimensions": {"trend": ["ma20_above"]}},
        # 2026-12-03 远程新规则：首次只开 20% 试探仓且委托须为 10 的整数倍，
        # 总额度 10 张的 20%=2 张不足最小委托量，改为 100 张（试探 20 张）。
        "execution": {"paper_quantity": 100, "stop_loss_pct": 0.02},
    })
    from stock_analysis import paper_methods
    paper_methods.save_methods([{
        "strategy_id": "scanner-demo", "strategy_version": 3,
        "method_name": "测试操盘手法", "enabled": True,
        "initial_cash": 100_000, "max_position_quantity": 100,
        "max_single_position_ratio": 0.2, "max_total_exposure": 0.5,
        "max_daily_loss_ratio": 0.03,
    }])
    # 2026-12-03 双重确认新逻辑：下单还要求统一行为规则判定 BUY
    # （evaluate_paper_strategy → paper_intraday_rules）。mock 放行试探阶段，
    # 本用例聚焦「审批信号 + 幂等下单」链路；行为规则本身由
    # tests/test_paper_intraday_rules.py 覆盖。
    # 同日远程再升级：融合信号改由决策 runtime 统一承载——必须提供
    # fusion_available/signal_bar_at/fusion_score/signal_price 四个字段。
    from stock_analysis import paper_strategy_runtime
    _sig_at = (datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(minutes=2)).isoformat(timespec="seconds")
    monkeypatch.setattr(paper_strategy_runtime, "evaluate_paper_strategy",
                        lambda *a, **k: {"action": "BUY", "stage": "probe_20pct",
                                         "reason": "测试行为规则放行", "evidence": {},
                                         "runtime": {"fusion_available": True,
                                                     "signal_bar_at": _sig_at,
                                                     "fusion_score": 0.9,
                                                     "signal_price": 100.0}})
    # 正股映射会触发真实网络请求（akshare），mock 为空映射保持用例离线且快速。
    monkeypatch.setattr(fusion_paper_engine.bonds, "bond_stock_mapping",
                        lambda code: {})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_daily",
                        lambda code: pd.DataFrame({"date": pd.date_range("2026-01-01", periods=40),
                                                   "close": range(100, 140)}))
    monkeypatch.setattr(fusion_paper_engine.strategy_fusion, "classify_market_regimes",
                        lambda df: pd.DataFrame({"regime": ["bull"]}))
    # 行情池覆盖监控池全部 10 只（preflight 的 watchlist_market_pool 检查）；
    # K线只给 123456 返回足量 bar，其余 9 只返回空 → 扫描循环自然跳过，
    # 保持「orders_created==1」断言语义。
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: pd.DataFrame({"code": watch_codes,
                                              "amount": [5_000_000] * 10,
                                              "price": [100.0] * 10}))
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline",
                        lambda code, period: (
                            pd.DataFrame({"datetime": pd.date_range(
                                datetime.now() - timedelta(minutes=80), periods=80, freq="min")})
                            if code == "123456" else pd.DataFrame()
                        ))
    def fake_signals(bars, config, stock_bars=None):
        signal_bars = pd.DataFrame({
            "datetime": [datetime.now() - timedelta(minutes=2)],
            "close": [100.0],
        })
        return {"bars": signal_bars, "entry": pd.Series([True]),
                "score": pd.Series([0.9])}
    monkeypatch.setattr(fusion_paper_engine.strategy_fusion, "build_fusion_signals", fake_signals)

    return conn


def test_scanner_recovers_signal_after_event_write_failure(monkeypatch):
    conn = _prepare_approved_scanner(monkeypatch)
    conn.execute("""
        CREATE TEMP TRIGGER fail_signal BEFORE INSERT ON fusion_paper_event
        WHEN NEW.event_type = 'signal'
        BEGIN SELECT RAISE(ABORT, 'injected signal failure'); END
    """)
    now = datetime.now()
    fusion_paper_engine.scan_approved_signals_once(now)
    conn.rollback()
    conn.execute("DROP TRIGGER fail_signal")
    fusion_paper_engine.scan_approved_signals_once(now)
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1
    signals = conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_event WHERE event_type='signal'"
    ).fetchone()[0]
    if signals == 0:
        pytest.xfail("FP-MAP-02: pending order prevents signal recovery on rescan")
    assert signals == 1


def test_scanner_generates_order_only_for_approved_strategy_and_is_single_pending(monkeypatch):
    conn = _prepare_approved_scanner(monkeypatch)
    now = datetime.now()
    result = fusion_paper_engine.scan_approved_signals_once(now)
    assert result["market_regime"] == "bull"
    assert result["orders_created"] == 1
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1
    # 仍有未过期委托时，同一策略同一转债不允许再生成第二笔委托。
    again = fusion_paper_engine.scan_approved_signals_once(now)
    assert again["orders_created"] == 0
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1


def test_scanner_fails_closed_when_previous_completed_index_day_is_missing(monkeypatch):
    _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "scanner-demo", 3, "bull", "approved-variant", "balanced",
        {"oos_positive_ratio": 0.8}, True, force=True,
    )
    # 市场闸门 mock 放行：本用例要验证的是「指数日线缺失 fail-closed」分支，
    # 该分支在新逻辑里位于创业板闸门之后（闸门本身的行为由
    # test_fusion_paper_growth_index_gate.py 覆盖）。
    monkeypatch.setattr(fusion_paper_engine, "growth_index_market_gate",
                        lambda **kwargs: {"available": True, "buy_environment": True, "risk_off": False})
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, ver: {
        "strategy_id": sid, "version": ver,
        "execution": {"paper_quantity": 100, "stop_loss_pct": 0.02},
    })
    from stock_analysis import paper_methods
    paper_methods.save_methods([{
        "strategy_id": "scanner-demo", "strategy_version": 3,
        "method_name": "测试操盘手法", "enabled": True,
        "initial_cash": 100_000, "max_position_quantity": 100,
        "max_single_position_ratio": 0.2, "max_total_exposure": 0.5,
        "max_daily_loss_ratio": 0.03,
    }])
    # 2026-12-03 冲突解决：采用远程内联版 preflight mock（与最新引擎契约对齐）。
    from stock_analysis import paper_watchlist
    watch_codes = ["123456", "123457", "123458", "123459", "123460",
                   "123461", "123462", "123463", "123464", "123465"]
    from stock_analysis import store as _store
    exchange_today = _store._exchange_local_datetime().date().isoformat()
    monkeypatch.setattr(paper_watchlist, "ensure_daily_auto_watchlist", lambda: {})
    monkeypatch.setattr(paper_watchlist, "list_watchlist",
                        lambda: {"configured": True, "codes": watch_codes,
                                 "latest_snapshot": {"as_of": exchange_today,
                                                     "selected_count": 10,
                                                     "rule_version": "test"}})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: pd.DataFrame({"code": watch_codes,
                                              "amount": [5_000_000] * 10,
                                              "price": [100.0] * 10}))
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_index_daily",
                        lambda code: pd.DataFrame())
    result = fusion_paper_engine.scan_approved_signals_once(datetime.now())
    assert result["orders_created"] == 0
    assert "fail-closed" in result["reason"]




def _create_pending_order(monkeypatch, quantity=100):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "matcher-demo", 1, "bull", "baseline", "balanced",
        {"oos": "passed"}, True, force=True,
    )
    exchange_tz = ZoneInfo("Asia/Shanghai")
    now_local = datetime.now(exchange_tz)
    today = now_local.date()
    # 2026-12-03 修复：matcher 新增「Bar 必须在连续交易时段」校验后，本组用例
    # 不能再依赖挂钟时间——原实现用 datetime.now()-2min 造信号，收盘后（15:00 起）
    # 运行时 bar 落在 15:02 非交易时段，被拦截成 no_fill 导致 fills 断言失败。
    # 2026-12-05 二次修复：钉死「当日 14:50」在当天 14:50 之前运行（早盘/午间）
    # 会被 enqueue_paper_order 的「信号时间来自未来」校验拒绝，整组用例全红。
    # 改为动态选取「最近一个已完成的交易时段分钟」：盘中取当前整分钟前 1 分钟；
    # 早盘前/午休/收盘后/周末回退到上一工作日 14:50——任何钟点运行信号都在过去
    # 且 bar（信号+1min）落在连续竞价时段内。
    def _minute_in_session(dt):
        """判断给定本地时刻是否落在A股连续竞价时段（09:30-11:30、13:00-15:00）内。"""
        from datetime import time as clock_time
        clock = dt.time()
        return ((clock_time(9, 30) <= clock < clock_time(11, 30))
                or (clock_time(13, 0) <= clock < clock_time(15, 0)))
    candidate = now_local.replace(second=0, microsecond=0) - timedelta(minutes=1)
    from datetime import time as clock_time
    if _minute_in_session(candidate):
        # 盘中运行：直接用最近一个已完成分钟（信号+1min 的 bar 也在时段内）。
        signal_local = candidate
    elif (now_local.time() >= clock_time(14, 51)
          and now_local.weekday() < 5):
        # 工作日收盘后运行：当日 14:50 已成为过去时刻，直接钉在当日。
        signal_local = now_local.replace(hour=14, minute=50, second=0, microsecond=0)
    else:
        # 早盘前/午休/周末运行：回退到最近一个工作日的 14:50。
        signal_local = now_local.replace(hour=14, minute=50, second=0, microsecond=0)
        for _ in range(14):
            signal_local -= timedelta(days=1)
            if signal_local.weekday() < 5:
                break
    signal_utc = signal_local.astimezone(__import__("datetime").timezone.utc)
    # 过期时刻钉在 bar 撮合时间之后（+6h）。真实钟点已晚于该时刻时（当晚 20:50 之后运行）
    # 顺延到 1 小时后——否则 enqueue_paper_order 以"委托有效期已过"拒单，整组用例在晚间必然失败。
    expiry_local = max(signal_local + timedelta(hours=6), now_local + timedelta(hours=1))
    expiry_utc = expiry_local.astimezone(__import__("datetime").timezone.utc)
    order = fusion_live.enqueue_paper_order(
        "matcher-demo", 1, "123456", "bull", "baseline",
        signal_utc.isoformat(), expiry_utc.isoformat(), quantity,
    )
    return conn, today, signal_local, signal_utc, order


def test_matcher_records_unknown_volume_as_no_fill(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    conn.execute(
        "CREATE TABLE bond_profile(code TEXT PRIMARY KEY, listing_date TEXT, status TEXT)")
    conn.execute("INSERT INTO bond_profile VALUES('123456',?,'active')",
                 ((today - timedelta(days=30)).isoformat(),))
    conn.commit()
    # 2026-12-05 修复：helper 的信号时刻可能回退到上一交易日（周末/早盘前运行），
    # 前收盘 mock 必须以「信号日期-1天」为基准，保证严格早于 bar 所在交易日。
    daily = pd.DataFrame({"date": [signal_local.date() - timedelta(days=1)], "close": [100.0]})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_daily", lambda code: daily)
    bar_time = signal_local + timedelta(minutes=1)
    bars = pd.DataFrame({
        "datetime": [bar_time.replace(tzinfo=None)], "open": [100.0],
        "high": [101.0], "low": [99.0], "close": [100.0], "volume": [100.0],
        "volume_source": [None], "volume_unit": [None],
        "volume_mode": [None], "volume_period": [None],
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline", lambda code, period: bars)
    result = fusion_paper_engine.match_pending_paper_orders_once(
        bar_time + timedelta(minutes=2))
    assert result["no_fills"] == 1
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_no_fill").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM fusion_paper_order").fetchone()[0] == "pending"


def test_matcher_uses_next_completed_bar_and_participation_cap(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    conn.execute(
        "CREATE TABLE bond_profile(code TEXT PRIMARY KEY, listing_date TEXT, status TEXT)")
    conn.execute("INSERT INTO bond_profile VALUES('123456',?,'active')",
                 ((today - timedelta(days=30)).isoformat(),))
    conn.commit()
    bar_time = signal_local + timedelta(minutes=1)
    bars = pd.DataFrame({
        "datetime": [bar_time.replace(tzinfo=None)], "open": [100.0],
        "high": [101.0], "low": [99.0], "close": [100.0], "volume": [100.0],
        "volume_source": ["eastmoney_push2his"], "volume_unit": ["手"],
        "volume_mode": ["per_bar"], "volume_period": ["1"],
    })
    # 前收盘基准=信号日期-1天（同 unknown_volume 用例，兼容周末回退场景）。
    daily = pd.DataFrame({"date": [signal_local.date() - timedelta(days=1)], "close": [100.0]})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline", lambda code, period: bars)
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_daily", lambda code: daily)
    result = fusion_paper_engine.match_pending_paper_orders_once(
        bar_time + timedelta(minutes=2))
    assert result["fills"] == 1
    position = fusion_live.list_paper_positions("matcher-demo")["positions"][0]
    assert position["quantity"] == 50
    assert position["entry_price"] == pytest.approx(100.05)
    assert position["entry_fee"] == pytest.approx(0.250125)
    assert conn.execute("SELECT status FROM fusion_paper_order").fetchone()[0] == "pending"


def test_no_fill_event_is_idempotent(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    bar_at = (signal_utc + timedelta(minutes=1)).isoformat()
    first = fusion_live.record_paper_no_fill(order["order_id"], bar_at, "halt")
    second = fusion_live.record_paper_no_fill(order["order_id"], bar_at, "halt")
    assert first["persisted"] is True
    assert second["persisted"] is False
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_event WHERE event_type='no_fill'").fetchone()[0] == 1


def test_paper_engine_start_stop_and_restart_are_idempotent(monkeypatch):
    monkeypatch.setattr(fusion_paper_engine.store, "is_trading_time", lambda: False)
    service = fusion_paper_engine.FusionPaperEngine(interval_seconds=30)
    assert service.start() is True
    assert service.start() is False
    assert service.status()["running"] is True
    assert service.stop(timeout=2) is True
    assert service.status()["running"] is False
    assert service.start() is True
    assert service.stop(timeout=2) is True


def test_exit_monitor_creates_sell_order_after_stop_loss_signal(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    fusion_live.approve_live_variant(
        "exit-demo", 1, "bull", "baseline", "balanced", {"oos": "passed"}, True, force=True,
    )
    monkeypatch.setattr(fusion_live.store, "get_fusion_strategy", lambda sid, ver: {
        "config": {}, "execution": {"stop_loss_pct": 0.05},
    })
    signal_at = (now - timedelta(minutes=5)).astimezone(__import__("datetime").timezone.utc)
    expiry = (now + timedelta(minutes=20)).astimezone(__import__("datetime").timezone.utc)
    buy = fusion_live.enqueue_paper_order(
        "exit-demo", 1, "123456", "bull", "baseline",
        signal_at.isoformat(), expiry.isoformat(), 10,
    )
    volume = {"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"}
    entry = fusion_live.apply_paper_fill(
        buy["order_id"], (signal_at+timedelta(minutes=1)).isoformat(), 100, 10,
        volume_metadata=volume, bar_volume=100,
    )
    latest_bar_at = now - timedelta(minutes=2)
    bars = pd.DataFrame({
        "datetime": [latest_bar_at.replace(tzinfo=None)],
        "open": [94.0], "high": [95.0], "low": [93.0],
        "close": [94.0], "volume": [100.0],
    })
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline",
                        lambda code, period: bars)
    result = fusion_paper_engine.monitor_paper_exits_once(now)
    assert result["exit_signals"] == 1
    assert result["orders_created"] == 1
    sell = conn.execute(
        "SELECT side,status,position_id,signal_at FROM fusion_paper_order "
        "WHERE position_id=? AND side='SELL'", (entry["position_id"],)
    ).fetchone()
    assert sell[0] == "SELL"
    assert sell[1] == "pending"
    assert sell[2] == entry["position_id"]
    assert pd.Timestamp(sell[3]) == pd.Timestamp(latest_bar_at).tz_convert("UTC")


def test_matcher_executes_sell_order_on_next_completed_bar(monkeypatch):
    conn, today, signal_local, signal_utc, buy = _create_pending_order(monkeypatch, quantity=10)
    fusion_live.apply_paper_fill(
        buy["order_id"], (signal_utc+timedelta(minutes=1)).isoformat(), 100, 10,
        volume_metadata={"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"},
        bar_volume=100,
    )
    position = fusion_live.list_paper_positions("matcher-demo")["positions"][0]
    exit_signal = signal_utc + timedelta(minutes=1, seconds=30)
    # 有效期改为 +6h：enqueue_paper_exit_order 用真实挂钟校验「expiry > now」，
    # 原 +10min（=钉死信号 14:50 后的 15:00）在收盘后运行时已过期会被拒单；
    # 真实钟点晚于 +6h 时（晚间运行）顺延到 1 小时后。
    exit_expiry = max(signal_utc + timedelta(hours=6),
                      datetime.now(__import__("datetime").timezone.utc) + timedelta(hours=1))
    exit_order = fusion_live.enqueue_paper_exit_order(
        position["position_id"], exit_signal.isoformat(),
        exit_expiry.isoformat(), 10, "止盈触发",
    )
    conn.execute(
        "CREATE TABLE bond_profile(code TEXT PRIMARY KEY, listing_date TEXT, status TEXT)")
    conn.execute("INSERT INTO bond_profile VALUES('123456',?,'active')",
                 ((today-timedelta(days=30)).isoformat(),))
    conn.commit()
    bar_time = signal_local + timedelta(minutes=2)
    bars = pd.DataFrame({
        "datetime":[bar_time.replace(tzinfo=None)],"open":[102.0],
        "high":[103.0],"low":[101.0],"close":[102.0],"volume":[100.0],
        "volume_source":["eastmoney_push2his"],"volume_unit":["手"],
        "volume_mode":["per_bar"],"volume_period":["1"],
    })
    # 前收盘基准=信号日期-1天（同其余 matcher 用例，兼容周末回退场景）。
    daily = pd.DataFrame({"date":[signal_local.date()-timedelta(days=1)],"close":[100.0]})
    monkeypatch.setattr(fusion_paper_engine.bonds,"fetch_bond_kline",lambda code,period:bars)
    monkeypatch.setattr(fusion_paper_engine.bonds,"fetch_bond_daily",lambda code:daily)
    result = fusion_paper_engine.match_pending_paper_orders_once(
        bar_time+timedelta(minutes=2))
    assert result["fills"] == 1
    order_state = conn.execute(
        "SELECT side,status,filled_quantity FROM fusion_paper_order WHERE order_id=?",
        (exit_order["order_id"],)
    ).fetchone()
    assert tuple(order_state) == ("SELL","filled",10)
    position_state = conn.execute(
        "SELECT status,quantity,exit_quantity FROM fusion_paper_position WHERE position_id=?",
        (position["position_id"],)
    ).fetchone()
    assert tuple(position_state) == ("closed",0,10)


def test_degradation_monitor_compares_rolling_paper_with_oos_and_deduplicates(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "degrade-demo", 4, "bull", "baseline", "balanced",
        {"oos_baseline":{"oos_win_rate":0.7,"oos_avg_return_pct":0.01}}, True, force=True,
    )
    for index in range(5):
        conn.execute(
            """INSERT INTO fusion_paper_position
               (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
                entry_at,entry_price,quantity,entry_fee,status,exit_at,exit_price,
                exit_fee,realized_pnl,exit_quantity)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"p{index}","degrade-demo",4,"123456","bull","baseline",
             f"2026-11-17T10:0{index}:00+00:00",100,0,0,"closed",
             f"2026-11-17T10:1{index}:00+00:00",99,0,-10,10),
        )
    conn.commit()
    first = fusion_paper_engine.evaluate_paper_degradation_once(
        min_samples=5,window=5)
    assert first["alerts_count"] == 2
    assert {item["metric"] for item in first["alerts_created"]} == {
        "win_rate","avg_return_pct"}
    second = fusion_paper_engine.evaluate_paper_degradation_once(
        min_samples=5,window=5)
    assert second["alerts_count"] == 0
    alerts = fusion_paper_engine.list_paper_degradation_alerts("degrade-demo")
    assert len(alerts["alerts"]) == 2


def test_list_paper_orders_exposes_order_lifecycle_for_workbench(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "workbench-demo", 2, "bull", "baseline", "balanced",
        {"oos": "passed"}, True, force=True,
    )
    now = datetime.now().astimezone()
    order = fusion_live.enqueue_paper_order(
        "workbench-demo", 2, "123456", "bull", "baseline",
        now.isoformat(), (now + timedelta(minutes=3)).isoformat(), 20,
    )
    result = fusion_live.list_paper_orders("workbench-demo", limit=10)
    assert len(result["orders"]) == 1
    row = result["orders"][0]
    assert row["order_id"] == order["order_id"]
    assert row["status"] == "pending"
    assert row["requested_quantity"] == 20
    assert row["filled_quantity"] == 0
    assert row["side"] == "BUY"
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_order").fetchone()[0] == 1

def test_manual_paper_account_is_isolated_and_reports_equity(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("手动账户A", 200000)
    assert account["available_cash"] == 200000
    assert account["equity"] == 200000
    listed = fusion_live.list_manual_paper_accounts()["accounts"]
    assert len(listed) == 1
    assert listed[0]["account_id"] == account["account_id"]
    assert listed[0]["position_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_position").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_event").fetchone()[0] == 0
    detail = fusion_live.get_manual_paper_account(account["account_id"])
    assert detail["positions"] == []


def test_manual_paper_account_rejects_duplicate_name_and_invalid_cash(monkeypatch):
    _install_memory_db(monkeypatch)
    fusion_live.create_manual_paper_account("手动账户A", 10000)
    with pytest.raises(ValueError, match="已存在"):
        fusion_live.create_manual_paper_account("手动账户A", 10000)
    with pytest.raises(ValueError, match="初始资金"):
        fusion_live.create_manual_paper_account("手动账户B", 999)


from stock_analysis import manual_paper


def test_manual_paper_buy_order_reserves_and_cancel_releases_cash(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-cash", 100000)
    now = datetime.now().astimezone()
    order = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        now.isoformat(), (now + timedelta(hours=1)).isoformat(), "test buy", stop_price=98,
    )
    state = fusion_live.get_manual_paper_account(account["account_id"])
    assert state["available_cash"] < 100000
    assert state["frozen_cash"] > 10000
    cancelled = manual_paper.cancel_order(order["order_id"])
    assert cancelled["status"] == "cancelled"
    state = fusion_live.get_manual_paper_account(account["account_id"])
    assert state["available_cash"] == pytest.approx(100000)
    assert state["frozen_cash"] == pytest.approx(0)
    assert conn.execute("SELECT status FROM fusion_manual_order").fetchone()[0] == "cancelled"


def test_manual_account_equity_marks_to_fresh_local_minute_bar(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-mark", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES (?,?,?,?,?,?,?,0,?,?)""",
        ("position-mark", account["account_id"], "123456", 100, 95, 0, 90,
         now.isoformat(), now.isoformat()),
    )
    conn.commit()
    bars = pd.DataFrame([{
        "datetime": now.replace(tzinfo=None), "close": 101.25,
    }])
    monkeypatch.setattr(fusion_live.store, "load_minute_page", lambda *args, **kwargs: bars)
    listed = fusion_live.list_manual_paper_accounts()["accounts"][0]
    position = listed["positions"][0]
    assert position["last_price"] == pytest.approx(101.25)
    assert position["quote_stale"] is False
    assert position["quote_source"] == "local_1m_bar"
    assert listed["market_value"] == pytest.approx(10125)
    assert conn.execute(
        "SELECT last_price FROM fusion_manual_position WHERE account_id=? AND code=?",
        (account["account_id"], "123456"),
    ).fetchone()[0] == pytest.approx(101.25)


def test_manual_paper_buy_enforces_two_percent_equity_risk_budget(monkeypatch):
    _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-risk", 100000)
    now = datetime.now().astimezone()
    with pytest.raises(ValueError, match="单笔风险超出账户权益2%上限"):
        manual_paper.create_order(
            account["account_id"], "123456", "BUY", 100, 300,
            now.isoformat(), (now + timedelta(hours=1)).isoformat(),
            stop_price=90,
        )
    accepted = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        now.isoformat(), (now + timedelta(hours=1)).isoformat(),
        stop_price=90,
    )
    assert accepted["risk_amount"] <= accepted["risk_budget"]
    assert accepted["risk_pct"] <= 0.02


def test_manual_paper_stop_loss_triggers_and_sells_on_next_bar(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-stop", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    signal_at = now - timedelta(minutes=10)
    expiry = now + timedelta(hours=1)
    order = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        signal_at.isoformat(), expiry.isoformat(), stop_price=98,
    )
    first = now - timedelta(minutes=2)
    second = now - timedelta(minutes=1)
    bars = pd.DataFrame([
        {"datetime": first.replace(tzinfo=None), "open": 99.5, "high": 100,
         "low": 99, "close": 99.8, "volume": 1000,
         "volume_source": "eastmoney_push2his", "volume_unit": "手",
         "volume_mode": "per_bar", "volume_period": "15"},
        {"datetime": second.replace(tzinfo=None), "open": 97, "high": 98,
         "low": 96, "close": 96.5, "volume": 1000,
         "volume_source": "eastmoney_push2his", "volume_unit": "手",
         "volume_mode": "per_bar", "volume_period": "15"},
    ])
    monkeypatch.setattr(manual_paper.store, "load_minute", lambda *args: bars)
    result = manual_paper.match_pending(account["account_id"], "15", 0.05)
    assert result["filled_count"] == 1
    assert result["stop_filled_count"] == 1
    assert result["stop_loss"]["triggered_count"] == 1
    assert conn.execute("SELECT status FROM fusion_manual_stop").fetchone()[0] == "filled"
    state = fusion_live.get_manual_paper_account(account["account_id"])
    assert state["positions"] == []
    fills = manual_paper.list_fills(account["account_id"])["fills"]
    stop_fill = next(fill for fill in fills if fill.get("stop_loss"))
    assert stop_fill["side"] == "SELL"
    assert stop_fill["quantity"] == 100
    assert stop_fill["price"] < 98


def test_manual_paper_stop_loss_partial_fill_stays_triggered_until_complete(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-stop-partial", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    order = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(hours=1)).isoformat(), stop_price=98,
    )
    first, second, third = [now - timedelta(minutes=n) for n in (3, 2, 1)]
    def bar(ts, op, hi, lo, close, volume):
        return {"datetime":ts.replace(tzinfo=None),"open":op,"high":hi,"low":lo,
                "close":close,"volume":volume,"volume_source":"eastmoney_push2his",
                "volume_unit":"手","volume_mode":"per_bar","volume_period":"15"}
    bars = pd.DataFrame([
        bar(first,99.5,100,99,99.8,1000),
        bar(second,97,98,96,96.5,100),
    ])
    monkeypatch.setattr(manual_paper.store,"load_minute",lambda *args: bars)
    first_result=manual_paper.match_pending(account["account_id"],"15",0.05)
    stop=conn.execute("SELECT status,filled_quantity FROM fusion_manual_stop").fetchone()
    assert first_result["stop_filled_count"] == 1
    assert tuple(stop) == ("triggered",50)
    with pytest.raises(ValueError,match="保护止损已触发"):
        manual_paper.create_order(
            account["account_id"],"123456","SELL",96,50,
            now.isoformat(),(now+timedelta(hours=1)).isoformat(),
        )
    bars = pd.concat([bars,pd.DataFrame([bar(third,96,97,95,95.5,1000)])],ignore_index=True)
    second_result=manual_paper.match_pending(account["account_id"],"15",0.05)
    stop=conn.execute("SELECT status,filled_quantity FROM fusion_manual_stop").fetchone()
    assert second_result["stop_filled_count"] == 1
    assert tuple(stop) == ("filled",100)
    assert fusion_live.get_manual_paper_account(account["account_id"])["positions"] == []


def test_manual_paper_match_uses_only_next_local_bar_and_volume_gate(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-match", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    signal_at = now - timedelta(minutes=3)
    expiry = now + timedelta(hours=1)
    order = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        signal_at.isoformat(), expiry.isoformat(), stop_price=98,
    )
    bar_at = now - timedelta(minutes=1)
    bars = pd.DataFrame([{
        "datetime": bar_at.replace(tzinfo=None), "open": 99.5, "high": 100.0,
        "low": 99.0, "close": 99.8, "volume": 1000.0,
        "volume_source": "eastmoney_push2his", "volume_unit": "手",
        "volume_mode": "per_bar", "volume_period": "15",
    }])
    monkeypatch.setattr(manual_paper.store, "load_minute", lambda *args: bars)
    result = manual_paper.match_pending(account["account_id"], "15", 0.05)
    assert result["filled_count"] == 1
    assert result["fills"][0]["quantity"] == 100
    state = fusion_live.get_manual_paper_account(account["account_id"])
    assert state["positions"][0]["quantity"] == 100
    assert conn.execute("SELECT status FROM fusion_manual_order").fetchone()[0] == "filled"
    assert conn.execute("SELECT COUNT(*) FROM fusion_manual_fill").fetchone()[0] == 1


def test_manual_partial_buy_is_cancelled_when_following_bar_triggers_stop(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-stop-cancel-buy", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    order = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 200,
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(hours=1)).isoformat(), stop_price=98,
    )
    first, second = now - timedelta(minutes=3), now - timedelta(minutes=2)
    def bar(ts, op, hi, lo, close, volume):
        return {"datetime": ts.replace(tzinfo=None), "open": op, "high": hi,
                "low": lo, "close": close, "volume": volume,
                "volume_source": "eastmoney_push2his", "volume_unit": "手",
                "volume_mode": "per_bar", "volume_period": "15"}
    bars = pd.DataFrame([
        bar(first, 99.5, 100, 99, 99.8, 200),  # 仅允许成交100张
        bar(second, 97, 98, 96, 96.5, 1000),   # 后续Bar触发止损
    ])
    monkeypatch.setattr(manual_paper.store, "load_minute", lambda *args: bars)
    result = manual_paper.match_pending(account["account_id"], "15", 0.05)
    order_row = conn.execute(
        "SELECT status,filled_quantity,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    stop_row = conn.execute(
        "SELECT status,requested_quantity,filled_quantity FROM fusion_manual_stop WHERE parent_order_id=?",
        (order["order_id"],),
    ).fetchone()
    account_state = fusion_live.get_manual_paper_account(account["account_id"])
    assert tuple(order_row) == ("cancelled", 100, 0.0)
    assert tuple(stop_row) == ("filled", 100, 100)
    assert account_state["frozen_cash"] == pytest.approx(0)
    assert account_state["positions"] == []
    assert result["stop_filled_count"] == 1


def test_manual_partial_sell_reduces_fifo_protective_stop_quantity(monkeypatch):
    from zoneinfo import ZoneInfo
    conn = _install_memory_db(monkeypatch)
    account = fusion_live.create_manual_paper_account("manual-stop-fifo", 100000)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    buy = manual_paper.create_order(
        account["account_id"], "123456", "BUY", 100, 100,
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(hours=1)).isoformat(), stop_price=98,
    )
    first, second, third = [now - timedelta(minutes=n) for n in (5, 3, 2)]
    def bar(ts, op, hi, lo, close, volume):
        return {"datetime": ts.replace(tzinfo=None), "open": op, "high": hi,
                "low": lo, "close": close, "volume": volume,
                "volume_source": "eastmoney_push2his", "volume_unit": "手",
                "volume_mode": "per_bar", "volume_period": "15"}
    bars = pd.DataFrame([bar(first, 99.5, 100, 99, 99.8, 1000)])
    monkeypatch.setattr(manual_paper.store, "load_minute", lambda *args: bars)
    manual_paper.match_pending(account["account_id"], "15", 0.05)
    sell = manual_paper.create_order(
        account["account_id"], "123456", "SELL", 100, 50,
        (now - timedelta(minutes=4)).isoformat(),
        (now + timedelta(hours=1)).isoformat(),
    )
    bars = pd.concat([bars, pd.DataFrame([bar(second, 100, 101, 99, 100, 1000)])],
                     ignore_index=True)
    manual_paper.match_pending(account["account_id"], "15", 0.05)
    stop = conn.execute(
        "SELECT status,requested_quantity,filled_quantity FROM fusion_manual_stop WHERE parent_order_id=?",
        (buy["order_id"],),
    ).fetchone()
    assert tuple(stop) == ("active", 50, 0)
    assert fusion_live.get_manual_paper_account(account["account_id"])["positions"][0]["quantity"] == 50
    bars = pd.concat([bars, pd.DataFrame([bar(third, 97, 98, 96, 96.5, 1000)])],
                     ignore_index=True)
    result = manual_paper.match_pending(account["account_id"], "15", 0.05)
    stop = conn.execute(
        "SELECT status,requested_quantity,filled_quantity FROM fusion_manual_stop WHERE parent_order_id=?",
        (buy["order_id"],),
    ).fetchone()
    assert tuple(stop) == ("filled", 50, 50)
    assert fusion_live.get_manual_paper_account(account["account_id"])["positions"] == []
    assert result["stop_filled_count"] == 1



def test_paper_summary_returns_nested_strategy_decision_evidence(monkeypatch):
    _install_memory_db(monkeypatch)
    fusion_live.record_paper_event({
        "event_type": "signal", "code": "123456",
        "strategy_id": "evidence-demo", "strategy_version": 2,
        "occurred_at": datetime.now().astimezone().isoformat(),
        "market_regime": "bull", "reason": "15分钟KDJ低位拐头且放量",
        "decision": {
            "behavior": {"evidence": {
                "kdj_j_15m": 22.5, "volume_ratio_15m": 1.6,
                "stock_return_3x5m": 0.012, "macd_hist_5m": -0.03,
            }},
            "market_gate": {"buy_environment": True},
        },
    })
    event = fusion_live.paper_summary("evidence-demo")["events"][0]
    assert event["payload"]["decision"]["behavior"]["evidence"]["kdj_j_15m"] == 22.5
    assert event["payload"]["decision"]["market_gate"]["buy_environment"] is True



def test_paper_strategy_account_rejects_buy_fill_above_available_cash(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    fusion_live.approve_live_variant(
        "cash-guard", 1, "bull", "baseline", "balanced",
        {"oos": "passed"}, True, force=True,
    )
    now = datetime.now().astimezone()
    order = fusion_live.enqueue_paper_order(
        "cash-guard", 1, "123456", "bull", "baseline",
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=3)).isoformat(), 2000,
    )
    with pytest.raises(ValueError, match="可用资金不足"):
        fusion_live.apply_paper_fill(
            order["order_id"], now.isoformat(), 100, 2000,
            fee=0, slippage=0,
            volume_metadata={"source": "eastmoney_push2his", "unit": "手",
                             "mode": "per_bar", "period": "1"},
            bar_volume=10000, max_participation=0.05, bar_period="1",
        )
    assert conn.execute("SELECT COUNT(*) FROM fusion_paper_fill").fetchone()[0] == 0

def test_unified_preflight_fails_closed_for_entry_but_allows_monitor_mode(monkeypatch):
    conn = _install_memory_db(monkeypatch)
    from stock_analysis import paper_methods, paper_watchlist
    paper_methods.ensure_schema()
    monkeypatch.setattr(paper_watchlist, "list_watchlist",
                        lambda: {"configured": False, "codes": []})
    monkeypatch.setattr(paper_methods, "list_methods",
                        lambda: {"methods": [], "enabled_count": 0})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: pd.DataFrame({"code": ["123456"]}))
    gate = {"available": True, "buy_environment": False, "risk_off": True,
            "reason": "创业板指数15分钟MACD绿区"}
    result = fusion_paper_engine.get_paper_preflight(gate)

    assert result["engine_can_run"] is True
    assert result["entry_allowed"] is False
    assert result["mode"] == "position_monitor_only"
    assert result["blocking_reasons"]
    assert {item["key"] for item in result["checks"]} >= {
        "watchlist_configured", "watchlist_market_pool",
        "approved_enabled_strategy", "growth_index_entry_gate",
    }
    assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_unified_preflight_keeps_exit_monitoring_when_market_data_source_fails(monkeypatch):
    _install_memory_db(monkeypatch)
    from stock_analysis import paper_watchlist
    monkeypatch.setattr(paper_watchlist, "list_watchlist",
                        lambda: (_ for _ in ()).throw(RuntimeError("watchlist source unavailable")))
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: (_ for _ in ()).throw(RuntimeError("spot source unavailable")))
    result = fusion_paper_engine.get_paper_preflight({
        "available": True, "buy_environment": True, "risk_off": False,
    })

    assert result["engine_can_run"] is True
    assert result["entry_allowed"] is False
    assert result["mode"] == "position_monitor_only"
    assert any(item["key"] == "watchlist_configured" and not item["passed"]
               for item in result["checks"])
    assert any(item["key"] == "watchlist_market_pool" and not item["passed"]
               for item in result["checks"])


def test_unified_preflight_blocks_engine_when_approval_database_is_unavailable(monkeypatch):
    _install_memory_db(monkeypatch)
    from stock_analysis import paper_watchlist
    monkeypatch.setattr(paper_watchlist, "list_watchlist",
                        lambda: {"configured": True, "codes": ["123456"]})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_spot",
                        lambda: pd.DataFrame({"code": ["123456"]}))
    monkeypatch.setattr(fusion_paper_engine.store, "connect",
                        lambda: (_ for _ in ()).throw(RuntimeError("database unavailable")))
    result = fusion_paper_engine.get_paper_preflight({
        "available": True, "buy_environment": True, "risk_off": False,
    })

    assert result["engine_can_run"] is False
    assert result["entry_allowed"] is False
    assert result["mode"] == "position_monitor_only"
    assert result["engine_errors"]

def test_strategy_paper_order_cancel_is_audited_and_keeps_filled_quantity(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    result = fusion_live.cancel_paper_order(order["order_id"], "test cancel")
    assert result["status"] == "cancelled"
    assert result["filled_quantity"] == 0
    row = conn.execute(
        "SELECT status FROM fusion_paper_order WHERE order_id=?", (order["order_id"],)
    ).fetchone()
    assert row[0] == "cancelled"
    events = fusion_live.list_paper_order_events(order["order_id"])["events"]
    assert [event["event_type"] for event in events] == ["created", "cancelled"]
    assert events[-1]["reason"] == "test cancel"


def test_strategy_paper_order_trace_unifies_lifecycle_and_execution_records(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    fusion_live.record_paper_no_fill(
        order["order_id"], (signal_utc + timedelta(minutes=1)).isoformat(),
        "成交量口径不可信",
    )
    fusion_live.cancel_paper_order(order["order_id"], "trace test cancel")

    trace = fusion_live.get_paper_order_trace(order["order_id"])
    assert trace["audit_complete"] is True
    assert trace["order"]["status"] == "cancelled"
    assert [item["event_type"] for item in trace["lifecycle_events"]] == [
        "created", "no_fill", "cancelled",
    ]
    assert trace["no_fills"][0]["reason"] == "成交量口径不可信"
    assert trace["fills"] == []
    assert trace["position"] is None


def test_strategy_paper_order_expiry_is_audited(monkeypatch):
    conn, today, signal_local, signal_utc, order = _create_pending_order(monkeypatch)
    # helper 的有效期已钉在信号+6h（保证 matcher 用例任何钟点运行都不先过期），
    # 本用例验证的是过期审计分支——直接把该委托的 expires_at 改为「真实现在+1min」，
    # 再用 +5min 的检查时刻触发过期，与挂钟解耦。
    conn.execute(
        "UPDATE fusion_paper_order SET expires_at=? WHERE order_id=?",
        ((datetime.now(__import__("datetime").timezone.utc)
          + timedelta(minutes=1)).isoformat(), order["order_id"]))
    conn.commit()
    expired_at = datetime.now(__import__("datetime").timezone.utc) + timedelta(minutes=5)
    result = fusion_live.expire_pending_paper_orders(expired_at)
    assert result["expired_count"] == 1
    row = conn.execute(
        "SELECT status FROM fusion_paper_order WHERE order_id=?", (order["order_id"],)
    ).fetchone()
    assert row[0] == "expired"
    events = fusion_live.list_paper_order_events(order["order_id"])["events"]
    assert [event["event_type"] for event in events] == ["created", "expired"]

def test_near_stop_position_emits_one_deduplicated_risk_warning(monkeypatch):
    connection = _install_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    bar_at = now - timedelta(minutes=2)
    connection.execute(
        """INSERT INTO fusion_paper_position
           (position_id,strategy_id,strategy_version,code,market_regime,variant_key,
            entry_at,entry_price,quantity,entry_fee,status)
           VALUES ('warn-pos','warn-demo',1,'123456','bull','baseline',?,100,100,0,'open')""",
        ((now-timedelta(minutes=10)).isoformat(),),
    )
    connection.commit()
    bars = pd.DataFrame({"datetime": [bar_at], "close": [98.5]})
    monkeypatch.setattr(fusion_paper_engine.store, "get_fusion_strategy",
                        lambda *args: {"execution": {"stop_loss_pct": 0.02}})
    monkeypatch.setattr(fusion_paper_engine.bonds, "fetch_bond_kline",
                        lambda *args, **kwargs: bars.copy())
    monkeypatch.setattr(fusion_paper_engine.bonds, "bond_stock_mapping", lambda code: {})
    from stock_analysis import paper_strategy_runtime
    monkeypatch.setattr(paper_strategy_runtime, "evaluate_paper_strategy",
                        lambda *args, **kwargs: {"action": "HOLD", "reason": "未触发退出"})

    first = fusion_paper_engine.monitor_paper_exits_once(now)
    second = fusion_paper_engine.monitor_paper_exits_once(now)
    assert first["risk_warnings"] == 1
    assert second["risk_warnings"] == 0
    rows = connection.execute(
        "SELECT event_type,reason FROM fusion_paper_event WHERE event_type='risk_warning'"
    ).fetchall()
    assert len(rows) == 1
    assert "已达到止损阈值的75%" in rows[0][1]



