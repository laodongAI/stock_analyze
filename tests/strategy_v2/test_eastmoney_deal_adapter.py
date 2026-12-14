from __future__ import annotations

import pytest

from backend.strategy_v2.application.eastmoney_deal_adapter import (
    EastMoneyDealMappingError,
    normalize_eastmoney_deals,
)


def _row(**overrides):
    value = {
        "trade_date": "2026-12-14",
        "ts": "09:35:12",
        "code": "123255",
        "side": "买入",
        "price": 118.25,
        "num": 10,
        "amount": 1182.5,
        "deal_no": "D-001",
        "order_no": "O-001",
    }
    value.update(overrides)
    return value


def _mapping():
    return {
        "O-001": {
            "run_id": "run-1",
            "snapshot_id": "snapshot-1",
            "timeframe": "5m",
            "strategy_version": "buy-v3",
            "v2_account_id": "paper-account-1",
            "v2_order_id": "paper-order-1",
        }
    }


def test_exact_order_mapping_and_verified_fee_make_candidate_eligible():
    result = normalize_eastmoney_deals(
        [_row(fee=0.12)],
        account_id="broker-account-1",
        timezone_name="Asia/Shanghai",
        order_mapping=_mapping(),
    )
    candidate = result["candidates"][0]
    assert result["accounting_eligible_count"] == 1
    assert candidate["accounting_eligible"] is True
    assert candidate["run_id"] == "run-1"
    assert candidate["snapshot_id"] == "snapshot-1"
    assert candidate["timestamp"] == "2026-12-14T09:35:12+08:00"
    assert candidate["external_deal_id"] == "D-001"
    assert candidate["fee"] == pytest.approx(0.12)


def test_missing_mapping_and_fee_are_blockers_not_guessed_values():
    result = normalize_eastmoney_deals(
        [_row(order_no="unknown-order")],
        account_id="broker-account-1",
        timezone_name="Asia/Shanghai",
        order_mapping=_mapping(),
    )
    candidate = result["candidates"][0]
    assert candidate["accounting_eligible"] is False
    assert candidate["run_id"] is None
    assert candidate["fee"] is None
    assert set(candidate["blockers"]) == {
        "UNMAPPED_V2_ORDER", "MISSING_VERIFIED_FEE"
    }


@pytest.mark.parametrize("side", ["买入撤单", "卖出方向未知", "", "COVER"])
def test_unknown_side_is_rejected(side):
    with pytest.raises(EastMoneyDealMappingError, match="unknown side"):
        normalize_eastmoney_deals(
            [_row(side=side)],
            account_id="broker-account-1",
            timezone_name="Asia/Shanghai",
            order_mapping=_mapping(),
        )


@pytest.mark.parametrize("quantity", [0, -1, 1.5, True, "abc"])
def test_invalid_quantity_is_rejected(quantity):
    with pytest.raises(EastMoneyDealMappingError, match="positive integer"):
        normalize_eastmoney_deals(
            [_row(num=quantity)],
            account_id="broker-account-1",
            timezone_name="Asia/Shanghai",
            order_mapping=_mapping(),
        )


def test_duplicate_deal_number_is_rejected():
    with pytest.raises(EastMoneyDealMappingError, match="duplicate broker deal_no"):
        normalize_eastmoney_deals(
            [_row(), _row()],
            account_id="broker-account-1",
            timezone_name="Asia/Shanghai",
            order_mapping=_mapping(),
        )


def test_missing_deal_number_is_rejected():
    with pytest.raises(EastMoneyDealMappingError, match="missing broker deal_no"):
        normalize_eastmoney_deals(
            [_row(deal_no="")],
            account_id="broker-account-1",
            timezone_name="Asia/Shanghai",
            order_mapping=_mapping(),
        )


def test_timezone_must_be_explicit_and_valid():
    with pytest.raises(EastMoneyDealMappingError, match="IANA timezone"):
        normalize_eastmoney_deals(
            [_row(fee=0.1)],
            account_id="broker-account-1",
            timezone_name="",
            order_mapping=_mapping(),
        )


def test_non_finite_price_is_rejected():
    with pytest.raises(EastMoneyDealMappingError, match="finite and positive"):
        normalize_eastmoney_deals(
            [_row(price=float("nan"), fee=0.1)],
            account_id="broker-account-1",
            timezone_name="Asia/Shanghai",
            order_mapping=_mapping(),
        )


def test_fill_identity_is_stable_and_scoped_to_broker_account():
    first = normalize_eastmoney_deals(
        [_row(fee=0.1)], account_id="account-a",
        timezone_name="Asia/Shanghai", order_mapping=_mapping(),
    )["candidates"][0]["fill_id"]
    repeated = normalize_eastmoney_deals(
        [_row(fee=0.1)], account_id="account-a",
        timezone_name="Asia/Shanghai", order_mapping=_mapping(),
    )["candidates"][0]["fill_id"]
    other_account = normalize_eastmoney_deals(
        [_row(fee=0.1)], account_id="account-b",
        timezone_name="Asia/Shanghai", order_mapping=_mapping(),
    )["candidates"][0]["fill_id"]
    assert first == repeated
    assert first != other_account


def test_deal_identity_includes_trade_date_when_broker_reuses_deal_number():
    rows = [
        _row(trade_date="2026-12-14", fee=0.1),
        _row(trade_date="2026-12-15", fee=0.1),
    ]
    result = normalize_eastmoney_deals(
        rows,
        account_id="broker-account-1",
        timezone_name="Asia/Shanghai",
        order_mapping=_mapping(),
    )
    assert result["candidates"][0]["fill_id"] != result["candidates"][1]["fill_id"]
