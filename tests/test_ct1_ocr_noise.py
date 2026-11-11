# -*- coding: utf-8 -*-
"""CT1：OCR 数值/代码提取的噪声鲁棒性（em_ocr.to_num / pick_code）。

负号丢失、全角减号、空格插值、千分位、纯占位符都必须给出确定结果。
"""
import pytest

from stock_analysis.em_ocr import pick_code, to_num


class TestToNum:
    @pytest.mark.parametrize("raw,expect", [
        ("-0. 391%", -0.391),          # OCR 在小数点后插空格 + 百分号
        ("212. 788", 212.788),
        ("−91.37", -91.37),            # 全角/数学减号 U+2212
        ("—91.37", -91.37),            # 破折号当负号
        ("1,234.56", 1234.56),         # 千分位
        ("1，234.56", 1234.56),        # 全角千分位
        ("166.938", 166.938),
        ("0.129%", 0.129),
        ("--", None),                  # 客户端「无数据」占位
        ("—", None),
        ("", None),
        (None, None),
        ("暂无", None),
        ("证券代码", None),
    ])
    def test_cases(self, raw, expect):
        assert to_num(raw) == expect

    def test_negative_not_lost(self):
        """负号是盈亏判断的生命线：-0.39% 绝不能读成 +0.39%。"""
        assert to_num("-0. 391%") < 0


class TestPickCode:
    @pytest.mark.parametrize("raw,expect", [
        ("118062", "118062"),
        ("118062 天准转债", "118062"),
        ("1 1 8 0 6 2", "118062"),        # OCR 空格打散：函数有意去空格后识别
        ("证券代码6", None),
        ("", None),
        (None, None),
        ("abc123", None),
        ("1180625", "118062"),            # 前 6 位命中（容忍尾部噪声）
    ])
    def test_cases(self, raw, expect):
        assert pick_code(raw) == expect
