# -*- coding: utf-8 -*-
"""CT6：下单校验、冷却与不确定委托的持久化去重锁。

只要无法证明实盘委托未提交，就必须记录为状态不确定并禁止重复下单。
"""
import pytest
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

from stock_analysis import em_client as ec
from stock_analysis import store, trading

CODE = "118062"


@pytest.fixture(autouse=True)
def isolate_legacy_order_tests_from_lifecycle_data(monkeypatch, request):
    """旧交易审计测试只验证各自目标；生命周期门禁由专门测试覆盖。"""
    monkeypatch.setattr(
        trading, "load_bond_lifecycle",
        lambda code: {"block_buy": False, "block_sell": False, "blockers": [],
                      "status": "clear", "event_feed_complete": True},
    )
    # 订单审计用例验证客户端/风控顺序；开盘观察期行为由专门的时间测试覆盖。
    if request.node.name != "test_opening_window_uses_shanghai_exchange_timezone":
        monkeypatch.setattr(store, "in_opening_window", lambda now=None: False)


def _last_audit(mgr):
    rows = mgr.list_orders(1)
    return rows[0] if rows else None


def test_trading_session_and_last_trading_day_use_shanghai_timezone(monkeypatch):
    from datetime import datetime, timezone, date
    monkeypatch.setattr(store, "is_trading_day", lambda day: day.weekday() < 5)
    # 01:45 UTC = 09:45 Shanghai，处于A股上午交易时段。
    assert store.is_trading_time(datetime(2026, 12, 1, 1, 45, tzinfo=timezone.utc))
    # 17:44 UTC = 次日01:44 Shanghai，不能误判为交易时段。
    assert not store.is_trading_time(datetime(2026, 12, 1, 17, 44, tzinfo=timezone.utc))
    # 07:30 UTC = 15:30 Shanghai，最近已收盘交易日仍为12月1日。
    assert store.last_trading_day(datetime(2026, 12, 1, 7, 30, tzinfo=timezone.utc)) == date(2026, 12, 1)
    # 06:00 UTC = 14:00 Shanghai，当日尚未收盘，回退到前一交易日。
    assert store.last_trading_day(datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)) == date(2026, 11, 30)


def test_opening_window_uses_shanghai_exchange_timezone():
    from datetime import datetime, timezone
    from stock_analysis.store import in_opening_window

    # 01:35 UTC = 09:35 Shanghai，必须处于开盘观察期。
    assert in_opening_window(datetime(2026, 12, 1, 1, 35, tzinfo=timezone.utc))
    # 01:45 UTC = 09:45 Shanghai，观察期刚结束。
    assert not in_opening_window(datetime(2026, 12, 1, 1, 45, tzinfo=timezone.utc))
    # 17:44 UTC = 01:44 次日上海时间，不应被识别为开盘观察期。
    assert not in_opening_window(datetime(2026, 12, 1, 17, 44, tzinfo=timezone.utc))
    # naive datetime 按交易所本地时间解释。
    assert in_opening_window(datetime(2026, 12, 1, 9, 35))


class TestLiveOrderFailureAudit:
    def test_client_error_logged_as_uncertain_and_locked(self, trade_manager, monkeypatch):
        """客户端连接/提交链路异常缺少未提交证据，必须按不确定状态锁定。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)

        def _boom():
            raise RuntimeError("客户端未运行")

        trade_manager.client = SimpleNamespace(ensure_connected=_boom)
        with pytest.raises(RuntimeError, match="客户端未运行"):
            trade_manager.place_order("buy", CODE, "1/4")
        audit = _last_audit(trade_manager)
        assert audit is not None and audit["status"] == "状态不确定"
        trade_manager._last_order[("buy", CODE)] = 0
        with pytest.raises(ValueError, match="尚未核实的实盘委托"):
            trade_manager.place_order("buy", CODE, "1/4")

    def test_announcement_feed_missing_blocks_live_buy(self, trade_manager, monkeypatch):
        """公告完整性未知时必须阻止买入，不能把“没有采集到事件”当成无风险。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        monkeypatch.setattr(trading, "load_bond_lifecycle", lambda code: {
            "block_buy": True, "block_sell": False,
            "blockers": ["公告事件历史完整性未知"], "status": "review_required",
        })
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: pytest.fail("公告不完整时不得触达交易客户端"))
        with pytest.raises(ValueError, match="生命周期风险门禁"):
            trade_manager.place_order("buy", CODE, "1/4")

    def test_unverified_not_shown_as_success(self, trade_manager, monkeypatch):
        """读回失败：返回 ok=False + 状态「已点击未确认」，前端据此弹强警告。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True, "rejected": False,
                                                   "dialog_text": ""},
            verify_order=lambda side, code, **kwargs: ("unverified", "委托读回失败"),
        )
        r = trade_manager.place_order("buy", CODE, "1/4")
        assert r["ok"] is False
        assert r["verify_status"] == "unverified"
        assert _last_audit(trade_manager)["status"] == "已点击未确认"


    def test_unverified_order_blocks_duplicate_after_cooldown(self, trade_manager, monkeypatch):
        """即使本地短冷却已过，状态不确定的实盘委托仍必须持久化阻止重下。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True},
            verify_order=lambda side, code, **kwargs: ("unverified", "客户端委托读回失败"),
        )
        result = trade_manager.place_order("buy", CODE, "1/4")
        assert result["verify_status"] == "unverified"
        trade_manager._last_order[("buy", CODE)] = 0
        with pytest.raises(ValueError, match="尚未核实的实盘委托"):
            trade_manager.place_order("buy", CODE, "1/4")

    def test_manual_not_submitted_resolution_is_audited_and_unlocks(self, trade_manager, monkeypatch):
        """人工确认券商端不存在该委托后，记录不可变审计事件并允许重新下单。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True},
            verify_order=lambda side, code, **kwargs: ("unverified", "客户端委托读回失败"),
        )
        result = trade_manager.place_order("buy", CODE, "1/4")
        order_id = result["order_id"]
        resolved = trade_manager.resolve_unverified_order(
            order_id, "not_submitted", "已核对券商当日委托和成交列表，均无该笔记录")
        assert resolved["status"] == "人工核实-未提交"
        audit = trade_manager.list_order_audit(order_id)
        assert [row["action"] for row in audit] == ["manual_not_submitted", "created"]
        trade_manager._last_order[("buy", CODE)] = 0
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True},
            verify_order=lambda side, code, **kwargs: ("confirmed", "读回到新委托"),
        )
        assert trade_manager.place_order("buy", CODE, "1/4")["verify_status"] == "confirmed"

    def test_confirmed_is_success(self, trade_manager, monkeypatch):
        """读回确认：ok=True + 审计「已确认委托」。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True, "rejected": False,
                                                   "dialog_text": ""},
            verify_order=lambda side, code, **kwargs: ("confirmed", "已读到客户端委托"),
        )
        r = trade_manager.place_order("buy", CODE, "1/4")
        assert r["ok"] is True
        assert _last_audit(trade_manager)["status"] == "已确认委托"

    def test_rejected_raises_and_audits_failed(self, trade_manager, monkeypatch):
        """读回废单：抛错 + 审计记「废单」。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: None,
            place_order=lambda side, code, ratio, price=None: {"clicked": True, "rejected": False,
                                                   "dialog_text": ""},
            verify_order=lambda side, code, **kwargs: ("failed", "客户端返回废单"),
        )
        with pytest.raises(RuntimeError, match="废单|拒绝"):
            trade_manager.place_order("buy", CODE, "1/4")
        assert _last_audit(trade_manager)["status"] == "废单"


class TestLiveGuards:
    """闪电面板下单链路的 fail-closed 守护（2026-11-10 新流程）。

    面板是自绘对话框，下单校验全靠 OCR——任何一步读不到/对不上都必须
    关面板、拒绝下单、绝不点击提交按钮。
    """

    def _mock_flash(self, monkeypatch, panel_text, qty=100):
        from stock_analysis import em_client as ec

        clicks = []

        def _click(hwnd, x, y, focus=True):
            clicks.append((x, y))

        monkeypatch.setattr(ec, "open_flash_dialog", lambda side, code, timeout=8.0: 12345)
        monkeypatch.setattr(ec, "flash_read_text", lambda hwnd: (panel_text, []))
        monkeypatch.setattr(ec, "close_flash_dialog", lambda hwnd=None: True)
        monkeypatch.setattr(ec, "click_flash", _click)
        monkeypatch.setattr(ec, "flash_read_qty", lambda hwnd: qty)
        return clicks

    def test_not_logged_in_fail_closed(self, monkeypatch):
        """面板读不到账户信息（未登录）：拒绝下单且不点任何按钮（A3.2 fail-closed）。"""
        clicks = self._mock_flash(monkeypatch, "闪买 普通交易 设置")   # 无「账户选择」
        with pytest.raises(RuntimeError, match="交易可能未登录"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert clicks == []

    def test_code_mismatch_fail_closed(self, monkeypatch):
        """面板带出的代码与目标不一致：拒绝下单（防把单下到别的标的）。"""
        text = ("闪买 账户选择 董建宇（5407****7751） 证券代码 123456 "
                "买入价格 100.000 可买数量 100张")
        clicks = self._mock_flash(monkeypatch, text)
        with pytest.raises(RuntimeError, match="不一致"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert clicks == []

    def test_wrong_side_fail_closed(self, monkeypatch):
        """买方向却弹了闪卖面板：拒绝下单。"""
        text = ("闪卖 账户选择 董建宇（5407****7751） 证券代码 118062 "
                "卖出价格 100.000 可卖数量 100张")
        clicks = self._mock_flash(monkeypatch, text)
        with pytest.raises(RuntimeError, match="面板"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert clicks == []

    def test_zero_qty_fail_closed(self, monkeypatch):
        """仓位折算后数量为 0（资金/持仓不足一手）：拒绝且绝不点提交按钮。"""
        text = ("闪买 账户选择 董建宇（5407****7751） 证券代码 118062 "
                "买入价格 100.000 可买数量 0张")
        clicks = self._mock_flash(monkeypatch, text, qty=0)
        with pytest.raises(RuntimeError, match="数量"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert ec.FLASH_SUBMIT_XY not in clicks   # 提交按钮未被点击

    def test_broker_panel_price_must_follow_001_tick(self, monkeypatch):
        """即使未传保护价，也必须校验客户端面板自动带出的申报价。"""
        text = ("闪买 账户选择 证券代码 118062 买入价格 100.0001 可买数量 100张")
        clicks = self._mock_flash(monkeypatch, text, qty=20)
        with pytest.raises(RuntimeError, match="0.001"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert ec.FLASH_SUBMIT_XY not in clicks

    def test_broker_panel_buy_quantity_must_be_lot_multiple(self, monkeypatch):
        """OCR读取到的实际下单张数也必须符合10张一手。"""
        text = ("闪买 账户选择 证券代码 118062 买入价格 100.000 可买数量 100张")
        clicks = self._mock_flash(monkeypatch, text, qty=5)
        with pytest.raises(RuntimeError, match="10张"):
            trading.EMClient().place_order("buy", CODE, "1/4")
        assert ec.FLASH_SUBMIT_XY not in clicks

    def test_happy_path_clicks_ratio_then_submit(self, monkeypatch):
        """全部校验通过：按顺序点击仓位按钮与提交按钮，不点清空/关闭。"""
        text = ("闪买 账户选择 董建宇（5407****7751） 证券代码 118062 "
                "买入价格 100.000 可买数量 100张")
        clicks = self._mock_flash(monkeypatch, text, qty=20)
        monkeypatch.setattr(trading.EMClient, "_read_confirm_dialog",
                            lambda self, hwnd: ("委托确认", None))
        monkeypatch.setattr(trading.time, "sleep", lambda s: None)
        monkeypatch.setattr(ec, "find_confirm_dialog", lambda timeout=0.0: None)
        r = trading.EMClient().place_order("buy", CODE, "1/4")
        assert r["clicked"] is True and r["qty"] == 20
        assert clicks == [ec.FLASH_RATIO_XY["1/4"], ec.FLASH_SUBMIT_XY]

    def test_closed_market_rejects_live_order(self, trade_manager, monkeypatch):
        """非交易时段实盘单必须拒绝（模拟单不受限）。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: False)
        with pytest.raises(ValueError, match="非交易时段"):
            trade_manager.place_order("buy", CODE, "1/4")

    def test_stale_quote_rejects_live_order(self, trade_manager, monkeypatch):
        """实盘行情超过最大允许年龄时必须 fail-closed。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 30.0)
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: pytest.fail("陈旧行情不应触达交易客户端"))
        with pytest.raises(ValueError, match="行情已过期"):
            trade_manager.place_order("buy", CODE, "1/4")


class TestSlippageGuard:
    """A3.3 滑点保护：确认价与提交瞬时现价偏离超过阈值必须拒单。"""

    def test_bond_limit_price_must_follow_001_tick(self, trade_manager):
        """可转债申报价格必须精确到 0.001 元。"""
        with pytest.raises(ValueError, match="0.001"):
            trade_manager.place_order("buy", CODE, "1/4", price=100.0001)

    def test_drift_over_limit_rejected(self, trade_manager, monkeypatch):
        """现价相对预估偏离 1% > 0.5% 阈值：拒单，避免按看不到的价格成交。"""
        monkeypatch.setattr(trade_manager, "_bond_price", lambda code: 101.0)
        with pytest.raises(ValueError, match="滑点超限"):
            trade_manager.place_order("buy", CODE, "1/4", expect_price=100.0)

    def test_drift_within_limit_accepted(self, trade_manager, monkeypatch):
        """偏离 0.2% 在阈值内：正常成交。"""
        trade_manager.add_position(CODE, 100.0, 100, mode="paper")
        monkeypatch.setattr(trade_manager, "_bond_price", lambda code: 100.2)
        r = trade_manager.place_order("sell", CODE, "1/4", expect_price=100.0)
        assert r["ok"] is True

    def test_missing_price_fail_closed(self, trade_manager, monkeypatch):
        """取不到现价：滑点保护无法校验 → fail-closed 拒单。"""
        monkeypatch.setattr(trade_manager, "_bond_price", lambda code: None)
        with pytest.raises(ValueError, match="无法获取现价"):
            trade_manager.place_order("buy", CODE, "1/4", expect_price=100.0)


class TestCooldown:
    def test_second_order_within_cooldown_rejected(self, trade_manager):
        """同代码同方向 10 秒冷却：第二次立即拒绝（防连点重复下单）。"""
        trade_manager.add_position(CODE, 100.0, 100, mode="paper")
        trade_manager.place_order("sell", CODE, "1/4")
        with pytest.raises(ValueError, match="重复下单"):
            trade_manager.place_order("sell", CODE, "1/4")

    def test_paper_failure_also_enters_cooldown(self, trade_manager):
        """冷却在业务校验前登记：失败的单也占冷却窗口（防高频重试）。"""
        with pytest.raises(ValueError):
            trade_manager.place_order("sell", CODE, "1/4")   # 无持仓 → 失败
        with pytest.raises(ValueError, match="重复下单"):
            trade_manager.place_order("sell", CODE, "1/4")   # 仍应被冷却拦住

class TestExactBrokerOrderMatching:
    def _row(self, *, order_no="A10001", ts=None, status="已报"):
        return {
            "trade_date": datetime.now().strftime("%Y-%m-%d"),
            "ts": (ts or datetime.now()).strftime("%H:%M:%S"),
            "code": CODE, "name": "测试转债", "side": "买入",
            "price": 101.234, "num": 20, "status": status, "order_no": order_no,
        }

    def test_matches_new_order_by_broker_order_number(self, monkeypatch):
        from stock_analysis import em_sync
        from stock_analysis.trading import EMClient

        row = self._row()
        monkeypatch.setattr(em_sync, "sync_orders", lambda: {"ok": True})
        monkeypatch.setattr(em_sync, "list_orders", lambda limit=200: [row])
        status, detail = EMClient().verify_order(
            "buy", CODE, submitted_at=datetime.now() - timedelta(seconds=2),
            baseline_counts=Counter(), expected_num=20, expected_price=101.234,
            receipt="委托已成功提交，委托编号：A10001")
        assert status == "confirmed"
        assert "A10001" in detail

    def test_old_order_is_not_mistaken_for_current_submission(self, monkeypatch):
        from stock_analysis import em_sync
        from stock_analysis.trading import EMClient

        row = self._row(ts=datetime.now() - timedelta(minutes=2))
        monkeypatch.setattr(em_sync, "sync_orders", lambda: {"ok": True})
        monkeypatch.setattr(em_sync, "list_orders", lambda limit=200: [row])
        status, detail = EMClient().verify_order(
            "buy", CODE, submitted_at=datetime.now(),
            baseline_counts=Counter(), expected_num=20, expected_price=101.234)
        assert status == "unverified"
        assert "唯一新增委托" in detail

    def test_ambiguous_new_orders_are_not_reported_as_confirmed(self, monkeypatch):
        from stock_analysis import em_sync
        from stock_analysis.trading import EMClient

        rows = [self._row(order_no="A10001"), self._row(order_no="A10002")]
        monkeypatch.setattr(em_sync, "sync_orders", lambda: {"ok": True})
        monkeypatch.setattr(em_sync, "list_orders", lambda limit=200: rows)
        status, detail = EMClient().verify_order(
            "buy", CODE, submitted_at=datetime.now() - timedelta(seconds=2),
            baseline_counts=Counter(), expected_num=20, expected_price=101.234)
        assert status == "unverified"
        assert "2 条候选委托" in detail




class TestLifecycleOrderGate:
    def test_incomplete_lifecycle_feed_blocks_live_buy_before_client(self, trade_manager, monkeypatch):
        """公告事件覆盖不完整时阻止新增实盘买入，且不得触达客户端。"""
        trade_manager.set_mode("live")
        monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
        monkeypatch.setattr(trading, "comparison_last_ok_age", lambda: 1.0)
        monkeypatch.setattr(
            trading, "load_bond_lifecycle",
            lambda code: {"block_buy": True, "block_sell": False,
                          "blockers": ["公告事件采集尚未确认完整"],
                          "status": "review_required", "event_feed_complete": False},
        )
        trade_manager.client = SimpleNamespace(
            ensure_connected=lambda: pytest.fail("生命周期门禁拒绝后不得连接交易客户端"))
        with pytest.raises(ValueError, match="生命周期风险门禁"):
            trade_manager.place_order("buy", CODE, "1/4")


def test_eastmoney_hotkey_whitelist_includes_safe_navigation_commands():
    """用户提供的导航快捷键可用，但不开放一键撤单、市价委托和条件单。"""
    safe = {
        "06", "061", "069", "03", "04", "01", "02", "05", "07", "09", "10", "12",
        "5", "6", "30", "301", "302", "303", "60", "65", "66", "80", "85", "86",
        "ZCPM", "ZJLX", "YBZX", "YLYC", "CWSJ", "XGQ", "21", "23", "24", "26",
    }
    assert safe.issubset(set(ec.HOTKEY_COMMANDS))
    assert "222" not in ec.HOTKEY_COMMANDS
    assert "244" not in ec.HOTKEY_COMMANDS
    assert "266" not in ec.HOTKEY_COMMANDS
    assert "DJMR" not in ec.HOTKEY_COMMANDS
    assert "ZYZS" not in ec.HOTKEY_COMMANDS


def test_eastmoney_hotkey_rejects_unlisted_or_dangerous_commands():
    """白名单外的危险快捷键不会触发任何键盘输入。"""
    for command in ("22", "222", "223", "224", "244", "266", "DJMR", "ZYZS", "+1", "ALT+X"):
        result = ec.send_hotkey(command)
        assert result["ok"] is False
        assert "非法指令" in result["msg"]


def test_ambiguous_cancel_hotkey_is_explicitly_disabled():
    """22在用户提供的版本表中表示撤当前，未实测前不能当作打开界面。"""
    result = ec.open_cancel_ui()
    assert result["ok"] is False
    assert "可能直接撤销当前委托" in result["msg"]
