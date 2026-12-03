# -*- coding: utf-8 -*-
"""CT3：模拟仓卖出按 num×ratio 折算——直接守护「1/4 仓回退全清」资金事故。

事故原状（审计 A3.4）：`int(num*frac/10)*10 or num` 在 30 张×1/4=0 时回退成
全仓卖出，1/4 仓指令直接清空持仓。修复后必须抛错拒绝。
"""
import pytest

from stock_analysis.trading import LOT_SIZE, PAPER_CASH
from stock_analysis import store

CODE = "118062"


@pytest.fixture(autouse=True)
def isolate_paper_order_tests_from_wall_clock_opening_window(monkeypatch):
    # 本文件验证模拟仓数量/手数规则；开盘15分钟买入保护由专门的时间门禁测试覆盖。
    monkeypatch.setattr(store, "in_opening_window", lambda now=None: False)


def _seed(mgr, num):
    mgr.add_position(CODE, 100.0, num, mode="paper")


class TestPaperSellLotFloor:
    def test_quarter_of_30_rejected_not_full_clear(self, trade_manager):
        """30 张 × 1/4 折算 0 张：必须拒绝，绝不能回退成全仓卖出。"""
        _seed(trade_manager, 30)
        with pytest.raises(ValueError, match="不足一手"):
            trade_manager.place_order("sell", CODE, "1/4")
        # 拒绝后持仓必须原封不动
        pos = trade_manager.positions.get(CODE, "paper")
        assert pos is not None and pos["num"] == 30

    def test_half_of_30_sells_10(self, trade_manager):
        _seed(trade_manager, 30)
        trade_manager.place_order("sell", CODE, "1/2")
        assert trade_manager.positions.get(CODE, "paper")["num"] == 20

    def test_full_of_30_clears_all(self, trade_manager):
        """全仓卖出必须清干净，不受整手折算截断。"""
        _seed(trade_manager, 30)
        trade_manager.place_order("sell", CODE, "1")
        assert trade_manager.positions.get(CODE, "paper") is None

    def test_quarter_of_130_sells_30(self, trade_manager):
        """130×0.25=32.5 → 截断到 30 张，正常成交。"""
        _seed(trade_manager, 130)
        trade_manager.place_order("sell", CODE, "1/4")
        assert trade_manager.positions.get(CODE, "paper")["num"] == 100

    def test_sell_more_than_held_clamped(self, trade_manager):
        """折算超过持仓时按持仓封顶（130 全仓卖 130，不会卖 140）。"""
        _seed(trade_manager, 130)
        trade_manager.place_order("sell", CODE, "1")
        assert trade_manager.positions.get(CODE, "paper") is None


class TestPaperBuy:
    def test_quarter_buy_lots_floor(self, trade_manager):
        """10000×0.25/100 = 25 张 → 截断 20 张。"""
        r = trade_manager.place_order("buy", CODE, "1/4")
        assert r["ok"] is True
        assert r["estimated_num"] == int(PAPER_CASH * 0.25 / 100.0 / LOT_SIZE) * LOT_SIZE
        assert trade_manager.positions.get(CODE, "paper")["num"] == 20

    def test_buy_amount_too_small_rejected(self, trade_manager):
        """价格极高导致折算不足一手：拒绝而不是买 0 张或回退。"""
        trade_manager._bond_price = lambda code: 3000.0   # 10000×0.25/3000 < 1手
        with pytest.raises(ValueError, match="不足一手"):
            trade_manager.place_order("buy", CODE, "1/4")


class TestOrderValidation:
    def test_num_must_be_lot_multiple(self, trade_manager):
        """显式数量必须 10 的整数倍（转债 1 手 10 张）。"""
        _seed(trade_manager, 100)
        with pytest.raises(ValueError, match="10的整数倍"):
            trade_manager.place_order("sell", CODE, "1/2", num=15)

    def test_ratio_must_be_known(self, trade_manager):
        _seed(trade_manager, 100)
        with pytest.raises(ValueError, match="仓位比例"):
            trade_manager.place_order("sell", CODE, "1/5")

    def test_sell_without_position_rejected(self, trade_manager):
        with pytest.raises(ValueError, match="模拟持仓中没有"):
            trade_manager.place_order("sell", "123131", "1/2")
