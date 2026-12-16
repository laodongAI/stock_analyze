from __future__ import annotations

import pytest

from domains.trading.fusion_paper_accounting import (
    allocate_weighted_average_sell_fill,
    weighted_average_buy_fill,
)


def test_weighted_average_buy_fill_matches_legacy_v1_formula():
    assert weighted_average_buy_fill(100.0, 10, 110.0, 10) == pytest.approx(105.0)


def test_weighted_average_sell_allocates_entry_fee_pro_rata():
    allocated, pnl, remaining_qty, remaining_fee = allocate_weighted_average_sell_fill(
        entry_price=105.0,
        open_quantity=20,
        remaining_entry_fee=2.0,
        sell_quantity=10,
        effective_exit_price=110.0,
        exit_fee=0.5,
    )
    assert allocated == pytest.approx(1.0)
    assert pnl == pytest.approx(48.5)
    assert remaining_qty == 10
    assert remaining_fee == pytest.approx(1.0)


def test_weighted_average_sell_rejects_overdrawn_quantity():
    with pytest.raises(ValueError, match="卖出数量"):
        allocate_weighted_average_sell_fill(100, 10, 1, 20, 105, 0.5)
