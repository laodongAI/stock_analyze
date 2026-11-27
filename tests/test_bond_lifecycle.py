from datetime import date

from stock_analysis.bond_lifecycle import evaluate_bond_lifecycle


def _profile():
    return {"code": "123456", "status": "active", "listing_date": "2022-01-01",
            "delist_date": None, "updated_at": "2026-11-27"}


def test_missing_profile_fails_closed_for_buy():
    result = evaluate_bond_lifecycle({}, {"expire_date": "2029-01-01"}, [],
                                     as_of=date(2026, 11, 27))
    assert result["hard_block"] is True
    assert result["block_buy"] is True
    assert "可转债基础档案" in result["missing_fields"][0]


def test_delisted_bond_is_blocked():
    result = evaluate_bond_lifecycle(
        {**_profile(), "status": "delisted", "delist_date": "2026-11-01"},
        {"expire_date": "2029-01-01"}, [], as_of=date(2026, 11, 27))
    assert result["hard_block"] is True
    assert result["block_sell"] is True


def test_expired_bond_is_blocked_and_near_maturity_warns():
    expired = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2026-11-01"}, [], as_of=date(2026, 11, 27))
    near = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2026-12-10"}, [], as_of=date(2026, 11, 27))
    assert expired["hard_block"] is True
    assert near["hard_block"] is False
    assert any(x["code"] == "maturity_30d" for x in near["alerts"])


def test_active_forced_redemption_blocks_new_buy_not_automatically_sell():
    event = {"event_type": "forced_redemption", "event_status": "announced",
             "announced_date": "2026-11-20", "last_trade_date": "2026-12-05"}
    result = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2029-01-01"}, [event],
        as_of=date(2026, 11, 27), event_feed_complete=True)
    assert result["block_buy"] is True
    assert result["block_sell"] is False


def test_unknown_event_status_is_review_not_assumed_active_or_safe():
    event = {"event_type": "forced_redemption", "event_status": "待确认状态"}
    result = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2029-01-01"}, [event],
        as_of=date(2026, 11, 27))
    assert result["hard_block"] is True
    assert result["block_buy"] is True
    assert any(x["code"] == "event_status_unrecognized" for x in result["alerts"])


def test_empty_event_history_is_explicitly_incomplete():
    result = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2029-01-01"}, [],
        as_of=date(2026, 11, 27))
    assert any(x["code"] == "event_feed_incomplete" for x in result["alerts"])
    assert result["block_buy"] is True
    assert "交易所公告事件历史完整性（强赎/回售/停复牌/最后交易日）" in result["missing_fields"]


def test_confirmed_suspension_blocks_both_sides():
    event = {"event_type": "suspension", "event_status": "suspended",
             "announced_date": "2026-11-27"}
    result = evaluate_bond_lifecycle(
        _profile(), {"expire_date": "2029-01-01"}, [event],
        as_of=date(2026, 11, 27), event_feed_complete=True)
    assert result["block_buy"] is True
    assert result["block_sell"] is True


def test_missing_critical_lifecycle_dates_blocks_live_buy_when_feed_complete():
    result = evaluate_bond_lifecycle(
        {**_profile(), "listing_date": None},
        {"expire_date": None}, [], as_of=date(2026, 11, 27),
        event_feed_complete=True)
    assert result["block_buy"] is True
    assert result["hard_block"] is False
    assert "上市日期" in result["missing_fields"]
    assert "债券到期日" in result["missing_fields"]
