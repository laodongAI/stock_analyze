# -*- coding: utf-8 -*-
"""网格识别与安全合并回归测试；不连接真实客户端。"""
from contextlib import nullcontext

import pytest
from PIL import Image, ImageDraw

from stock_analysis import em_grid, em_sync


def _table_image():
    img = Image.new("RGB", (800, 500), "white")
    draw = ImageDraw.Draw(img)
    xs, ys = [100, 200, 300, 400, 500], [260, 300, 340, 380]
    for y in ys:
        draw.line((xs[0], y, xs[-1], y), fill="black", width=1)
    for x in xs:
        draw.line((x, ys[0], x, ys[-1]), fill="black", width=1)
    return img


def test_grid_detects_cells_and_preserves_negative_values():
    img = _table_image()
    texts = iter(["证券代码", "证券名称", "持仓数量", "成本价",
                  "", "", "", "", "123456", "测试转债", "-10", "-0.839",
                  "123456", "测试转债", "-10", "-0.839"])

    def recognize(crop):
        return next(texts, ""), 0.95

    grid = em_grid.detect_grid(img)
    assert grid is not None and grid.complete
    table = em_grid.parse_table(img, recognize)
    assert table["fields"] == ["code", "name", "num", "cost"]
    assert table["rows"][0]["num"] == -10
    assert table["rows"][0]["cost"] == -0.839
    assert table["rows"][0]["raw"]["num"] == "-10"


def test_grid_detects_upper_query_layout():
    img = Image.new("RGB", (800, 500), "white")
    draw = ImageDraw.Draw(img)
    xs, ys = [100, 200, 300, 400], [100, 140, 180, 220]
    for y in ys:
        draw.line((xs[0], y, xs[-1], y), fill="black")
    for x in xs:
        draw.line((x, ys[0], x, ys[-1]), fill="black")
    grid = em_grid.detect_grid(img)
    assert grid is not None and grid.xs == tuple(xs) and grid.ys == tuple(ys)


def test_wrong_tab_is_rejected_before_persistence(monkeypatch):
    monkeypatch.setattr(em_sync.em_grid, "parse_table", lambda *args: {
        "fields": ["code", "name", "num", "cost"], "table_type": "order", "rows": [],
    })
    with pytest.raises(RuntimeError, match="页签不一致"):
        em_sync._grid_table(_table_image(), "position")


def test_metrics_accept_separate_label_and_value():
    items = [
        {"text": "总资产", "x": 100, "y": 20},
        {"text": "100,200.50", "x": 200, "y": 20},
        {"text": "可用资金 -1,200.00", "x": 100, "y": 40},
        {"text": "持仓盈亏", "x": 100, "y": 60},
        {"text": "-33.20", "x": 200, "y": 60},
        {"text": "当日参考盈亏0", "x": 100, "y": 80},
        {"text": "719.22", "x": 200, "y": 80},
    ]
    assert em_grid.parse_metrics(items) == {
        "total": 100200.5, "avail": -1200, "position_pnl": -33.2, "day_pnl": 719.22,
    }


def _mock_grid_sync(monkeypatch, table):
    monkeypatch.setattr(em_sync.em_client, "gui_session", lambda name: nullcontext())
    # reanchor 参数（持仓自动同步用）需透传：mock 接受但不使用，恒返回新图
    monkeypatch.setattr(em_sync, "_fingerprint_gate",
                        lambda kind, force=False, reanchor=True: _table_image())
    monkeypatch.setattr(em_sync, "save_snapshot", lambda img=None: "fake.png")
    monkeypatch.setattr(em_sync, "_grid_table", lambda img, kind: table)
    monkeypatch.setattr(em_sync, "_price_map", lambda: {})
    em_sync.reset_incremental()


def _clear_em_tables():
    with em_sync._conn() as conn:
        for table in ("em_position", "em_order", "em_deal", "em_account"):
            conn.execute(f"DELETE FROM {table}")


def _order(order_no="O1", status="已报", num=10):
    return {"time": "10:00:00", "code": "123456", "name": "测试转债", "side": "证券买入",
            "price": 100.0, "num": num, "status": status, "order_no": order_no,
            "filled_num": 0, "filled_amount": 0.0, "avg_price": None, "market": "沪市A股",
            "raw": {"time": "10:00:00", "code": "123456", "side": "证券买入",
                    "price": "100", "num": str(num), "order_no": order_no}}


def test_orders_merge_updates_and_keep_offscreen(monkeypatch):
    _clear_em_tables()
    table = {"fields": ["code", "name"], "rows": [_order()], "items": [], "table_complete": False}
    _mock_grid_sync(monkeypatch, table)
    em_sync.sync_orders(force=True)
    em_sync.sync_orders(force=True)
    assert em_sync._conn().execute("SELECT COUNT(*) FROM em_order").fetchone()[0] == 1

    table["rows"] = [_order(status="已成")]
    em_sync.sync_orders(force=True)
    assert em_sync._conn().execute("SELECT status FROM em_order").fetchone()[0] == "已成"

    table["rows"] = [_order(order_no="O2")]
    em_sync.sync_orders(force=True)
    rows = em_sync.list_orders()
    assert {row["order_no"] for row in rows} == {"O1", "O2"}


def test_advisor_reconciles_current_batch_without_assuming_complete_coverage(monkeypatch):
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from infrastructure.repositories.advisor_context import broker_snapshot
    from stock_analysis import store

    _clear_em_tables()
    reader = SimpleNamespace(store=store.DB_PATH)
    table = {"fields":["code","name"], "rows":[dict(_order(num=40), filled_num=20, status="部成"), _order("O2")],
             "items":[],"table_complete":False}
    _mock_grid_sync(monkeypatch, table)
    em_sync.sync_orders(force=True)
    table["rows"] = [dict(_order(), deal_no=n, raw={"order_no":"O1","deal_no":n}) for n in ("D1","D2")]
    for _ in range(2):
        em_sync.sync_deals(force=True)
    assert em_sync._conn().execute("SELECT count(*) FROM em_deal").fetchone()[0] == 2
    now = datetime.now()
    result = broker_snapshot(reader, "123456", now)
    assert not result["complete"]
    assert sorted(o["remaining"] for o in result["orders"]) == [10,20]
    assert not any(o["matched"] for o in broker_snapshot(reader, "123456", now+timedelta(seconds=16))["orders"])
    table["rows"] = [_order("O2")]
    em_sync.sync_orders(force=True)
    assert not next(o for o in broker_snapshot(reader,"123456",datetime.now())["orders"] if o["num"]==40)["matched"]


def test_orders_without_identifier_update_partial_fill(monkeypatch):
    _clear_em_tables()
    first = _order(order_no="", num=10)
    table = {"fields": ["code", "name"], "rows": [first], "items": [], "table_complete": False}
    _mock_grid_sync(monkeypatch, table)
    em_sync.sync_orders(force=True)
    table["rows"] = [_order(order_no="", num=4)]
    em_sync.sync_orders(force=True)
    rows = em_sync.list_orders()
    assert len(rows) == 1 and rows[0]["num"] == 4


def test_deals_deduplicate_by_identifier(monkeypatch):
    _clear_em_tables()
    row = {"time": "10:00:00", "code": "123456", "name": "测试转债", "side": "证券买入",
           "price": 100.0, "num": 10, "amount": 1000.0, "deal_no": "D1", "order_no": "O1",
           "market": "沪市A股", "shareholder": "A1", "raw": {"deal_no": "D1"}}
    table = {"fields": ["code", "name"], "rows": [row], "items": [], "table_complete": False}
    _mock_grid_sync(monkeypatch, table)
    em_sync.sync_deals(force=True)
    em_sync.sync_deals(force=True)
    assert em_sync._conn().execute("SELECT COUNT(*) FROM em_deal").fetchone()[0] == 1
    assert em_sync.list_deals()[0]["deal_no"] == "D1"


def test_full_position_viewport_does_not_delete_offscreen(monkeypatch):
    _clear_em_tables()
    with em_sync._conn() as conn:
        conn.execute("INSERT INTO em_position(code,name,num) VALUES ('999999','屏外持仓',1)")
    rows = [{"code": str(100000 + i), "name": "测试", "num": 1, "avail": 1, "cost": 100,
             "last": 101, "pnl_pct": 1, "pnl_amt": 1, "day_pnl": 0, "day_pnl_pct": 0,
             "buy_price": 100} for i in range(8)]
    table = {"fields": ["code", "name"], "rows": rows, "items": [], "table_complete": True}
    _mock_grid_sync(monkeypatch, table)
    result = em_sync.sync_positions(force=True)
    assert result["count"] == 8
    codes = {row["code"] for row in em_sync.list_positions()}
    assert "999999" in codes
    assert "未删除" in result["msg"]


def test_account_persists_expanded_metrics(monkeypatch):
    _clear_em_tables()
    img = _table_image()
    monkeypatch.setattr(em_sync.em_client, "gui_session", lambda name: nullcontext())
    monkeypatch.setattr(em_sync.em_client, "capture_pane", lambda: (img, (0, 0, 800, 500)))
    monkeypatch.setattr(em_sync, "_click_text", lambda *args: True)
    monkeypatch.setattr(em_sync, "save_snapshot", lambda img=None: "fake.png")
    metrics = {"total": 1000, "avail": 200, "market_value": 800, "withdraw": 100,
               "position_pnl": -20, "day_pnl": 5}
    monkeypatch.setattr(em_sync.em_grid, "parse_account_metrics",
                        lambda image, recognize: (metrics, [], object()))
    result = em_sync.sync_account()
    assert result["ok"] is True
    account = em_sync.latest_account()
    assert account["withdraw"] == 100 and account["position_pnl"] == -20
    assert account["day_pnl"] == 5
