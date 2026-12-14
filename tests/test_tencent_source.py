# -*- coding: utf-8 -*-
"""腾讯行情源单测：解析、单位口径与降级接口（全部离线，不触网）。

样本来自 2026-12-14 本机实测响应（东财本地沉淀对照校准：转债/正股成交量均为「手」，
K线字段序为 时间,开,收,高,低,量）。
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from stock_analysis import tencent_source as tx

# 实测快照样本（GBK 接口返回的一行，字段序 [1]名 [3]现价 [4]昨收 [5]开 [6]量(手)
# [30]时间 [31]涨跌 [32]涨跌幅 [33]高 [34]低 [37]额(万元)）
# 索引 0-8 共 9 个显式字段 + 索引 9-29 共 21 个占位 + 索引 30 起的时间/涨跌/高低/额
_SNAP_BOND = ('v_sh111012="1~福新转债~111012~655.137~633.424~659.000~663090~0~0~'
              + "~".join(["0"] * 21) +
              '~20261214161446~21.713~3.43~665.200~637.677~655.137/663090/430584~'
              '663090~430584~0.00~0~0~~~~0.0000~0.0000~0~ ~ZQ-KZZ~";')
_SNAP_STOCK = ('v_sh605488="1~福莱新材~605488~50.32~48.94~51.00~317472~0~0~'
               + "~".join(["0"] * 21) +
               '~20261214161432~1.38~2.82~51.51~47.85~50.32/317472/157775~'
               '317472~157775~0.00~0~0~~~~0.0000~0.0000~0~ ~GP-A~";')

# 实测分钟K线样本：注意第2/3列是 开/收（不是 开/高）
_MKLINE = {"code": 0, "data": {"sz127045": {"m5": [
    ["202612111400", "110.800", "110.872", "110.900", "110.700", "1000.00", {}, "0.000"],
    ["202612111405", "110.872", "110.779", "110.877", "110.745", "1153.00", {}, "0.000"],
]}}}

# 实测日线样本
_DKLINE = {"code": 0, "data": {"sz127045": {"day": [
    ["2026-12-11", "110.980", "110.740", "112.349", "110.402", "142210.000"],
    ["2026-12-14", "111.000", "112.500", "112.900", "110.900", "150000.000"],
]}}}


def _patch_get(monkeypatch, responses: dict[str, str]):
    """把 tencent_source._get 替换为按 URL 子串查表的离线桩。"""
    def fake_get(url, params=None, decode="utf-8", priority="normal", timeout=12.0):
        haystack = url + json.dumps(params or {}, ensure_ascii=False)
        for key, value in responses.items():
            if key in haystack:
                return value
        raise AssertionError(f"未预置的腾讯请求：{haystack[:120]}")
    monkeypatch.setattr(tx, "_get", fake_get)


def test_symbol_prefix_rules_match_sina_convention():
    """代码前缀规则：转债 11 开头沪、其余深；正股 6/9/5 沪、4/8 北交所。"""
    assert tx.bond_symbol("113001") == "sh113001"
    assert tx.bond_symbol("127045") == "sz127045"
    assert tx.stock_symbol("600000") == "sh600000"
    assert tx.stock_symbol("300750") == "sz300750"
    assert tx.stock_symbol("830799") == "bj830799"


def test_quotes_parses_snapshot_fields_and_units(monkeypatch):
    """快照解析：现价/昨收/涨跌幅/量(手)/额(元=万元×1e4) 与 pre_open 语义。"""
    _patch_get(monkeypatch, {"qt.gtimg.cn": _SNAP_BOND + _SNAP_STOCK})
    out = tx.quotes(["sh111012", "sh605488"])
    bond = out["sh111012"]
    assert bond["name"] == "福新转债"
    assert bond["price"] == pytest.approx(655.137)
    assert bond["prev_close"] == pytest.approx(633.424)
    assert bond["chg_pct"] == pytest.approx(3.43)
    assert bond["volume"] == pytest.approx(663090)          # 手，原样透传
    assert bond["amount"] == pytest.approx(430584 * 10000)  # 万元 → 元
    assert bond["pre_open"] is False


def test_quotes_pre_open_falls_back_to_prev_close(monkeypatch):
    """开盘前现价为 0：以昨收充当现价、涨跌幅 0、标记 pre_open。"""
    line = ('v_sh111012="1~福新转债~111012~0.000~633.424~0.000~0~0~0~'
            + "~".join(["0"] * 21) + '~20261214091500~0.000~0.00~0.000~0.000~0/0/0~0~0~0~";')
    _patch_get(monkeypatch, {"qt.gtimg.cn": line})
    out = tx.quotes(["sh111012"])
    assert out["sh111012"]["pre_open"] is True
    assert out["sh111012"]["price"] == pytest.approx(633.424)
    assert out["sh111012"]["chg_pct"] == 0.0


def test_kline_minute_field_order_is_open_close_high_low(monkeypatch):
    """分钟K线字段序 [时间,开,收,高,低,量] 解析（与常见 o,h,l,c 不同，顺序不可错）。"""
    _patch_get(monkeypatch, {"mkline": json.dumps(_MKLINE)})
    df = tx.kline("sz127045", 5)
    assert len(df) == 2
    last = df.iloc[-1]
    assert last["datetime"] == pd.Timestamp("2026-12-11 14:05")
    assert last["open"] == pytest.approx(110.872)
    assert last["close"] == pytest.approx(110.779)
    assert last["high"] == pytest.approx(110.877)
    assert last["low"] == pytest.approx(110.745)
    assert last["volume"] == pytest.approx(1153.0)   # 手：与东财本地沉淀比值 1.0


def test_kline_daily_and_window(monkeypatch):
    """日线解析 + minute_window 的 beg/end 窗口裁剪。"""
    _patch_get(monkeypatch, {"fqkline": json.dumps(_DKLINE)})
    df = tx.daily("sz127045", "bond")
    assert [str(d.date()) for d in df["date"]] == ["2026-12-11", "2026-12-14"]
    cut = df[df["date"] >= pd.Timestamp("2026-12-14")]
    assert len(cut) == 1


def test_kline_error_payload_raises(monkeypatch):
    """code!=0 的业务错误必须上抛，让降级链感知并换源。"""
    _patch_get(monkeypatch, {"mkline": json.dumps({"code": -1, "msg": "bad"})})
    with pytest.raises(ValueError, match="返回错误"):
        tx.kline("sz127045", 5)


def test_bond_quotes_columns_are_sina_compatible(monkeypatch):
    """bond_quotes 输出列与 sina_source.bond_quotes 完全同构（降级链可互换）。"""
    _patch_get(monkeypatch, {"qt.gtimg.cn": _SNAP_BOND})
    df = tx.bond_quotes(["111012"])
    assert list(df.columns) == ["code", "name", "price", "chg_pct", "open",
                                "high", "low", "volume", "amount"]
    assert df.iloc[0]["code"] == "111012"


def test_stock_quotes_returns_plain_dict(monkeypatch):
    """正股批量报价：{6位代码: {...}}，供比价表重建的 stock_price/stock_chg 映射。"""
    _patch_get(monkeypatch, {"qt.gtimg.cn": _SNAP_STOCK})
    out = tx.stock_quotes(["605488"])
    assert out["605488"]["price"] == pytest.approx(50.32)
    assert out["605488"]["chg_pct"] == pytest.approx(2.82)
