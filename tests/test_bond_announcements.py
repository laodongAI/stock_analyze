# -*- coding: utf-8 -*-
"""东财发行人公告采集与分类规则测试。"""
from stock_analysis.bond_announcements import classify_announcement, _extract_page


def test_no_redemption_commitment_is_not_classified_as_forced_redemption():
    result = classify_announcement("关于未来六个月不行使可转换公司债券提前赎回权的公告")
    assert result["event_type"] == "no_redemption_commitment"
    assert result["review_status"] == "pending"
    assert result["classification_confidence"] == "low"


def test_forced_redemption_notice_is_only_a_review_candidate():
    result = classify_announcement("关于实施公司可转换债券赎回暨摘牌的公告")
    assert result["event_type"] == "forced_redemption"
    assert result["review_status"] == "pending"


def test_unrelated_announcement_is_retained_without_event_candidate():
    assert classify_announcement("关于召开年度股东大会的通知") is None


def test_extract_page_requires_valid_list_and_total():
    rows, total = _extract_page({"data": {"list": [{"art_code": "x"}], "total_hits": "1"}})
    assert len(rows) == 1
    assert total == 1


def test_extract_page_does_not_invent_total():
    rows, total = _extract_page({"data": {"list": []}})
    assert rows == []
    assert total is None
