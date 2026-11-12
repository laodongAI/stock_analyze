# -*- coding: utf-8 -*-
"""测试公共夹具：数据库隔离（绝不碰真实 data_cache/store.db）。

关键：store.DB_PATH 必须在 trading 模块被导入**之前**替换——trading 在模块级
创建 manager 实例时会立刻建连并缓存到 threading.local，之后再改路径无效。
conftest 由 pytest 最先导入，在这里完成切库是唯一可靠时机。
"""
import os
import sys
import tempfile
from pathlib import Path

# 保证从项目根导入（pytest 任意工作目录都可用）
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402  必须在 sys.path 注入之后导入（见模块 docstring）
from stock_analysis import store  # noqa: E402  同上：切库动作依赖导入顺序，不能提前

# 临时库 + 丢弃任何已存在的线程连接
_TMP_DIR = tempfile.mkdtemp(prefix="sa_test_db_")
store.DB_PATH = os.path.join(_TMP_DIR, "test_store.db")
store._local.conn = None


@pytest.fixture(autouse=True)
def _clean_trade_tables():
    """每个测试前清空交易三表：用例之间零状态泄漏。

    表由 trading 模块导入时创建；单独跑不依赖 trading 的用例文件时表还不存在，
    此时跳过清理而不是报错（否则 pytest 无法按文件独立运行）。
    """
    with store.connect() as c:
        existing = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("trade_position", "trade_order", "trade_config"):
            if table in existing:
                c.execute(f"DELETE FROM {table}")
        c.commit()
    yield


@pytest.fixture()
def trade_manager(monkeypatch):
    """干净 TradeManager：临时库 + 打桩的行情价格/名称（不走网络）。"""
    from stock_analysis import trading

    m = trading.TradeManager()
    monkeypatch.setattr(m, "_bond_price", lambda code: 100.0)
    monkeypatch.setattr(m, "_bond_name", lambda code: "测试转债")
    return m
