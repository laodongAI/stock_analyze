# -*- coding: utf-8 -*-
"""CT2：表格解析（em_ocr.parse_table / group_rows）的手工构造用例。

覆盖：长词优先表头映射、左侧菜单排除、同列多块拼接、无表头/空输入。
不加载 OCR 引擎（不调 ocr()），只测纯解析逻辑。
"""
import pytest

from stock_analysis.em_ocr import group_rows, parse_positions, parse_table


def _cell(text, x, y, score=1.0):
    """构造一个 OCR 文本块（parse_table 的输入格式）。"""
    return {"text": text, "score": score, "x": x, "y": y,
            "left": x - 20, "right": x + 20}


def _positions_items():
    """资金持仓页的最小 OCR 结果：表头 + 1 行数据 + 左菜单噪声。"""
    return [
        # 左侧菜单（必须整体排除，不能并进数据列）
        _cell("历史成交", 60, 130), _cell("银证转账", 60, 160),
        # 表头行（y=100）：注意「持仓盈亏比例」必须优先于「持仓盈亏」
        _cell("证券代码", 200, 100), _cell("证券名称", 300, 100),
        _cell("持仓盈亏比例", 500, 100), _cell("持仓盈亏", 620, 100),
        _cell("成本价", 700, 100),
        # 数据行（y=130）
        _cell("118062", 200, 130), _cell("天准", 290, 130), _cell("转债", 320, 130),
        _cell("-0.391%", 500, 130), _cell("-91.37", 620, 130),
        _cell("166.847", 700, 130),
    ]


class TestGroupRows:
    def test_same_row_y_tolerance(self):
        items = [_cell("a", 100, 100), _cell("b", 200, 111), _cell("c", 300, 126)]
        rows = group_rows(items)
        assert len(rows) == 2      # 100/111 同行，126 分行

    def test_cells_sorted_by_x(self):
        rows = group_rows([_cell("b", 200, 100), _cell("a", 100, 100)])
        assert [c["text"] for c in rows[0]["cells"]] == ["a", "b"]


class TestParseTable:
    def test_long_word_header_mapping(self):
        """「持仓盈亏比例」和「持仓盈亏」必须映射到不同字段，不能互相吃掉。"""
        t = parse_table(_positions_items())
        assert set(t["fields"]) >= {"code", "name", "pnl_pct", "pnl_amt", "cost"}

    def test_menu_excluded(self):
        t = parse_table(_positions_items())
        assert len(t["rows"]) == 1
        rec = t["rows"][0]
        assert "历史成交" not in rec.get("code", "") + rec.get("name", "")
        assert rec["code"] == "118062"

    def test_same_column_multiblock_concat(self):
        """名称被拆成两块时按顺序拼回「天准转债」。"""
        rec = parse_table(_positions_items())["rows"][0]
        assert rec["name"] == "天准转债"

    def test_no_header_returns_empty(self):
        items = [_cell("随便什么", 100, 100)]
        t = parse_table(items)
        assert t["fields"] == [] and t["rows"] == []

    def test_empty_input(self):
        t = parse_table([])
        assert t["rows"] == []


class TestParsePositions:
    def test_numeric_fields(self):
        rows = parse_positions(_positions_items())
        assert len(rows) == 1
        r = rows[0]
        assert r["code"] == "118062"
        assert r["name"] == "天准转债"
        assert r["cost"] == 166.847
        assert r["pnl_pct"] == pytest.approx(-0.391)
        assert r["pnl_amt"] == pytest.approx(-91.37)

    def test_summary_row_skipped(self):
        """没有代码的汇总行（如「合计」）跳过，不入持仓。"""
        items = _positions_items() + [_cell("合计", 200, 160), _cell("3", 500, 160)]
        rows = parse_positions(items)
        assert all(r["code"] != "" for r in rows)
        assert len(rows) == 1
