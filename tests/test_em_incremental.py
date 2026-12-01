# -*- coding: utf-8 -*-
"""东方财富交易识别性能化改造的基线测试（P0 增量识别 / P1 句柄缓存 / P2 语义模型+审计）。

核心验收（对应用户指标）：
  - 界面连续 100 次无变化 → 完整 OCR 只发生 1 次；
  - 帧指纹对光标/像素级抖动不敏感，对真实数据变化敏感；
  - HWND 缓存 TTL 内不重复 EnumWindows，死句柄自动失效；
  - with_meta 语义模型结构完整、不覆盖业务值；
  - gui_session 结束自动落 gui_audit 审计表。

全部用 monkeypatch 隔离真实客户端/网络/OCR 引擎，可在无 GUI 环境跑。
"""
import numpy as np
import pytest
from PIL import Image

from stock_analysis import em_client, em_ocr, em_sync


# ---------------- 测试夹具 ----------------

def _make_img(seed: int = 42) -> Image.Image:
    """构造固定内容的小图（模拟面板截图）。"""
    rng = np.random.RandomState(seed)
    arr = rng.randint(60, 200, (200, 400, 3), dtype=np.uint8)
    return Image.fromarray(arr, "RGB")


def _fake_items() -> list:
    """构造「资金持仓」页的 OCR 文本块（表头 + 一行鼎龙转债持仓）。"""
    return [
        {"text": "资金持仓", "score": 0.99, "x": 60, "y": 20, "left": 20, "right": 100},
        {"text": "证券代码", "score": 0.99, "x": 40, "y": 40, "left": 20, "right": 60},
        {"text": "证券名称", "score": 0.99, "x": 120, "y": 40, "left": 100, "right": 140},
        {"text": "持仓数量", "score": 0.99, "x": 200, "y": 40, "left": 180, "right": 220},
        {"text": "可用数量", "score": 0.99, "x": 280, "y": 40, "left": 260, "right": 300},
        {"text": "成本价", "score": 0.99, "x": 350, "y": 40, "left": 330, "right": 370},
        {"text": "123255", "score": 0.99, "x": 40, "y": 70, "left": 20, "right": 60},
        {"text": "鼎龙转债", "score": 0.99, "x": 120, "y": 70, "left": 100, "right": 140},
        {"text": "80", "score": 0.99, "x": 200, "y": 70, "left": 180, "right": 220},
        {"text": "80", "score": 0.99, "x": 280, "y": 70, "left": 260, "right": 300},
        {"text": "255.282", "score": 0.99, "x": 350, "y": 70, "left": 330, "right": 370},
    ]


@pytest.fixture()
def patched_sync(monkeypatch):
    """把 em_sync 的截图/点击/OCR/快照/比价全部打桩，并统计调用次数。"""
    counters = {"capture": 0, "ocr": 0, "click_tab": 0}
    state = {"img": _make_img(1)}          # 可变当前帧（测试里换图模拟界面变化）

    def fake_capture_pane(pane_hwnd=None, focus=False):
        counters["capture"] += 1
        return state["img"], (0, 0, 400, 200)

    def fake_ocr(img):
        counters["ocr"] += 1
        return _fake_items()

    def fake_click_tab(name, pane_hwnd=None):
        counters["click_tab"] += 1

    monkeypatch.setattr(em_client, "capture_pane", fake_capture_pane)
    monkeypatch.setattr(em_client, "click_tab", fake_click_tab)
    monkeypatch.setattr(em_ocr, "ocr", fake_ocr)
    monkeypatch.setattr(em_sync, "save_snapshot", lambda img=None: "fake.png")
    monkeypatch.setattr(em_sync, "_price_map", lambda: {})
    monkeypatch.setattr(em_sync, "_click_text", lambda *args: False)
    # 资金内联解析默认打桩为空（不触发额外 OCR）：本夹具专注验证持仓「指纹门控」
    # 的 OCR 次数；资金内联逻辑由 test_sync_positions_inline_account 等专项用例覆盖。
    monkeypatch.setattr(em_sync, "_read_account", lambda img: ({}, [], None, img))
    em_sync.reset_incremental()            # 用例间零状态泄漏
    yield counters, state
    em_sync.reset_incremental()


# ---------------- P0：帧指纹与差异检测 ----------------

def test_fingerprint_identical_unchanged():
    """同一帧指纹必须判定为无变化。"""
    img = _make_img(7)
    fp1 = em_client.frame_fingerprint(img)
    fp2 = em_client.frame_fingerprint(img)
    assert not em_client.frame_changed(fp1, fp2)


def test_fingerprint_tolerates_pixel_jitter():
    """模拟行情闪动/光标：仅 0.5% 像素 ±2 微扰 → 仍判定无变化。"""
    img = _make_img(9)
    arr = np.asarray(img).astype(np.int16)
    rng = np.random.RandomState(0)
    n_px = arr.shape[0] * arr.shape[1]
    idx = rng.choice(n_px, size=int(n_px * 0.005), replace=False)
    flat = arr.reshape(-1, 3)
    flat[idx // 3] += rng.randint(-2, 3, size=(len(idx), 3))
    jittered = Image.fromarray(np.clip(flat.reshape(arr.shape), 0, 255).astype(np.uint8))
    assert not em_client.frame_changed(em_client.frame_fingerprint(img),
                                       em_client.frame_fingerprint(jittered))


def test_fingerprint_detects_real_change():
    """完全不同内容（换页签/数据大变）→ 必须判定为有变化。"""
    fp_a = em_client.frame_fingerprint(_make_img(1))
    fp_b = em_client.frame_fingerprint(_make_img(2))
    assert em_client.frame_changed(fp_a, fp_b)


def test_fingerprint_roi_box():
    """ROI 框选：只改框外区域 → 框内指纹不变。"""
    img_a = _make_img(3)
    arr = np.asarray(img_a).copy()
    arr[:, 300:, :] = 255                  # 只改右侧 1/4（框外）
    img_b = Image.fromarray(arr)
    box = (0, 0, 280, 200)                 # 左侧 ROI
    assert not em_client.frame_changed(
        em_client.frame_fingerprint(img_a, box=box),
        em_client.frame_fingerprint(img_b, box=box))


# ---------------- P0：增量识别门控（核心验收） ----------------

def test_100_nochange_only_one_ocr(patched_sync):
    """用户验收标准：界面连续 100 次无变化 → 完整 OCR 仅 1 次。"""
    counters, _state = patched_sync
    results = [em_sync.sync_positions() for _ in range(100)]
    assert counters["ocr"] == 1, f"OCR 应只跑 1 次，实际 {counters['ocr']} 次"
    assert counters["click_tab"] == 1, "click_tab 也应只在首轮发生"
    assert counters["capture"] == 101, "首轮额外截图用于定位文本锚点，后续每轮仍轻量对比指纹"
    assert results[0].get("skipped") is None          # 首轮完整识别
    assert all(r.get("skipped") for r in results[1:])  # 后续全部跳过
    assert all(r["count"] == 1 for r in results)       # 结果一致可用


def test_change_triggers_reocr(patched_sync):
    """界面真实变化（换图）→ 指纹触发第二次 OCR。"""
    counters, state = patched_sync
    em_sync.sync_positions()
    assert counters["ocr"] == 1
    state["img"] = _make_img(2)            # 模拟持仓表刷新出新内容
    r = em_sync.sync_positions()
    assert counters["ocr"] == 2
    assert not r.get("skipped")


def test_force_bypasses_gate(patched_sync):
    """force=True（用户手动刷新）→ 无视指纹每次都 OCR。"""
    counters, _state = patched_sync
    em_sync.sync_positions()
    em_sync.sync_positions(force=True)
    assert counters["ocr"] == 2


def test_orders_deals_share_gate(patched_sync):
    """委托/成交页签共用门控：切页签必须 click_tab + OCR，回同页签走缓存。"""
    counters, _state = patched_sync
    em_sync.sync_orders()
    assert counters["click_tab"] == 1
    em_sync.sync_deals()                   # 换页签：重新点击+识别
    assert counters["click_tab"] == 2 and counters["ocr"] == 2
    em_sync.sync_orders()                  # 切回 order：又要点
    assert counters["click_tab"] == 3
    em_sync.sync_orders()                  # 同页签无变化：跳过 OCR
    assert counters["click_tab"] == 3 and counters["ocr"] == 3


# ---------------- P1：HWND 缓存 ----------------

def test_hwnd_cache_hit(monkeypatch):
    """TTL 内二次查找不再 EnumWindows；校验通过返回缓存句柄。"""
    calls = {"enum": 0}
    fake_hwnd = 12345

    def fake_enum(callback, _param):
        calls["enum"] += 1
        callback(fake_hwnd, None)
        return True

    monkeypatch.setattr(em_client.win32gui, "EnumWindows", fake_enum)
    monkeypatch.setattr(em_client.win32gui, "IsWindowVisible", lambda h: True)
    monkeypatch.setattr(em_client.win32gui, "GetWindowText",
                        lambda h: em_client.CLIENT_TITLE)
    monkeypatch.setattr(em_client.win32gui, "GetWindowRect",
                        lambda h: (0, 0, 2560, 1400))
    monkeypatch.setattr(em_client.win32gui, "IsWindow", lambda h: True)
    em_client.invalidate_hwnd_cache()

    assert em_client.find_main_hwnd() == fake_hwnd
    assert em_client.find_main_hwnd() == fake_hwnd     # 缓存命中
    assert calls["enum"] == 1, "第二次查找应走缓存"


def test_hwnd_cache_invalidates_dead_handle(monkeypatch):
    """缓存句柄失效（IsWindow=False）→ 自动回退全量枚举。"""
    calls = {"enum": 0}

    def fake_enum(callback, _param):
        calls["enum"] += 1
        callback(222 if calls["enum"] == 2 else 111, None)
        return True

    monkeypatch.setattr(em_client.win32gui, "EnumWindows", fake_enum)
    monkeypatch.setattr(em_client.win32gui, "IsWindowVisible", lambda h: True)
    monkeypatch.setattr(em_client.win32gui, "GetWindowText",
                        lambda h: em_client.CLIENT_TITLE)
    monkeypatch.setattr(em_client.win32gui, "GetWindowRect",
                        lambda h: (0, 0, 2560, 1400))
    # 第一次枚举得 111；之后 111 判死，第二次枚举得 222
    monkeypatch.setattr(em_client.win32gui, "IsWindow", lambda h: h != 111)
    em_client.invalidate_hwnd_cache()

    assert em_client.find_main_hwnd() == 111
    assert em_client.find_main_hwnd() == 222   # 死句柄触发重枚举
    assert calls["enum"] == 2


# ---------------- P2：语义模型 ----------------

def test_with_meta_structure():
    """with_meta 六要素齐全，业务值不被元数据覆盖。"""
    meta = em_ocr.with_meta(12, "holdings_table", _fake_items(), validated=True)
    assert meta["value"] == 12
    assert meta["source"] == "holdings_table"
    assert meta["method"] == "rapidocr"
    assert meta["validated"] is True
    assert 0.9 <= meta["confidence"] <= 1.0
    assert "T" in meta["recognized_at"]          # ISO 时间戳


def test_sync_positions_carries_meta(patched_sync):
    """同步结果带 _meta 且与原字段并存（向后兼容：只增不改）。"""
    _counters, _state = patched_sync
    r = em_sync.sync_positions()
    assert r["_meta"]["source"] == "holdings_table"
    assert r["count"] == 1 and r["rows"]         # 原契约字段不受影响


# ---------------- P2：GUI 操作审计 ----------------

def test_gui_audit_hook_writes_table():
    """gui_session 结束自动落 gui_audit（em_sync 导入时已注册钩子）。"""
    with em_client.gui_session("审计测试流程"):
        pass
    rows = em_sync._conn().execute(
        "SELECT action, ok FROM gui_audit WHERE action=?", ("审计测试流程",)).fetchall()
    assert len(rows) >= 1
    assert rows[-1][1] == 1                      # ok=1


def test_gui_audit_records_failure():
    """流程抛异常 → 审计 ok=0，异常照常上抛。"""
    with pytest.raises(ValueError):
        with em_client.gui_session("审计失败流程"):
            raise ValueError("boom")
    row = em_sync._conn().execute(
        "SELECT ok FROM gui_audit WHERE action=?", ("审计失败流程",)).fetchone()
    assert row is not None and row[0] == 0


# ---------------- PP-OCRv6 适配器（L3 引擎开关，2026-12-01） ----------------
# 红线：v6 接入后 ocr()/recognize_cell() 的返回结构不许变。
# 以下用例用桩引擎验证 _V6Adapter 两种模式的转换正确性（不加载真实模型）。

class _StubV6Output:
    """新版 rapidocr 返回对象的桩（只含适配器用到的三个字段）。"""

    def __init__(self, boxes=None, txts=None, scores=None):
        self.boxes = boxes      # 文本框数组 (N,4,2)
        self.txts = txts        # 文本列表
        self.scores = scores    # 置信度数组


class _StubV6Engine:
    """新版 RapidOCR 引擎桩：返回预置输出并记录调用参数。"""

    def __init__(self, out):
        self.out = out          # 预置的 _StubV6Output
        self.calls = []         # 每次调用的 kwargs，用于断言 use_det/use_cls 透传

    def __call__(self, arr, **kwargs):
        self.calls.append(kwargs)
        return self.out


def test_v6_adapter_full_pipeline_structure():
    """整图模式 → [[box, text, score], ...]，与旧版 ocr() 解析口径一致。"""
    out = _StubV6Output(
        boxes=np.array([[[0, 0], [10, 0], [10, 5], [0, 5]]], dtype=np.float32),
        txts=["123255"], scores=np.array([0.98]))
    adapter = em_ocr._V6Adapter(_StubV6Engine(out))
    result, elapse = adapter(np.zeros((8, 16, 3), dtype=np.uint8))
    assert elapse is None
    assert len(result) == 1
    box, text, score = result[0]
    assert text == "123255" and score == 0.98
    assert np.asarray(box).shape == (4, 2)


def test_v6_adapter_rec_only_structure():
    """单元格模式（use_det=False）→ [[text, score], ...]，recognize_cell 依赖此结构。"""
    out = _StubV6Output(txts=["鼎龙转债"], scores=np.array([0.95]))
    engine = _StubV6Engine(out)
    adapter = em_ocr._V6Adapter(engine)
    result, _ = adapter(np.zeros((8, 16, 3), dtype=np.uint8), use_det=False, use_cls=False)
    assert engine.calls[0]["use_det"] is False      # 参数透传
    assert result == [["鼎龙转债", 0.95]]


def test_v6_adapter_empty_result():
    """无识别结果 → (None, None)，与旧版约定一致（下游按空列表处理）。"""
    adapter = em_ocr._V6Adapter(_StubV6Engine(_StubV6Output()))
    assert adapter(np.zeros((8, 16, 3), dtype=np.uint8)) == (None, None)


def test_v6_adapter_ocr_end_to_end(monkeypatch):
    """单例换成适配器后，em_ocr.ocr() 输出字段（x/y/left/right）完全兼容。"""
    out = _StubV6Output(
        boxes=np.array([[[2, 3], [12, 3], [12, 8], [2, 8]]], dtype=np.float32),
        txts=[" 12.35 "], scores=np.array([0.9]))
    monkeypatch.setattr(em_ocr, "_engine", em_ocr._V6Adapter(_StubV6Engine(out)))
    items = em_ocr.ocr(Image.new("RGB", (16, 12)))
    assert len(items) == 1
    it = items[0]
    assert it["text"] == "12.35"                     # 首尾空白已去除
    assert it["x"] == 7.0 and it["y"] == 5.5         # 中心坐标
    assert it["left"] == 2.0 and it["right"] == 12.0  # 左右边界


def test_v6_adapter_recognize_cell_end_to_end(monkeypatch):
    """recognize_cell 直接消费适配器 rec-only 结构，文本与置信度正确返回。"""
    out = _StubV6Output(txts=["80"], scores=np.array([0.88]))
    monkeypatch.setattr(em_ocr, "_engine", em_ocr._V6Adapter(_StubV6Engine(out)))
    text, score = em_ocr.recognize_cell(Image.new("RGB", (30, 16)))
    assert text == "80" and score == 0.88


# ---------------- 需求1：持仓同步内联解析资金 ----------------

def test_sync_positions_inline_account(patched_sync, monkeypatch):
    """持仓同步时一并解析并落库资金（同弹窗一次截图两用），account_ok=True。"""
    _counters, _state = patched_sync
    metrics = {"total": 45705.66, "avail": 9100.15, "market_value": 36605.41,
               "withdraw": 9100.15, "position_pnl": -77.84, "day_pnl": 719.22}
    # 资金解析打桩为完整结果（真实环境依赖网格 OCR，这里只验证内联接线）
    monkeypatch.setattr(em_sync, "_read_account",
                        lambda img: (dict(metrics), [], "grid", img))
    r = em_sync.sync_positions()
    assert r["ok"] is True and r["account_ok"] is True
    assert r["account"]["total"] == 45705.66
    # 资金确实写入了 em_account 表
    row = em_sync._conn().execute(
        "SELECT total, avail FROM em_account ORDER BY ts DESC LIMIT 1").fetchone()
    assert row is not None and row[0] == 45705.66


def test_sync_positions_account_failure_not_break(patched_sync, monkeypatch):
    """资金解析抛异常不能影响持仓同步：持仓仍 ok，account_ok=False。"""
    _counters, _state = patched_sync

    def boom(img):
        raise RuntimeError("资金区 OCR 失败")

    monkeypatch.setattr(em_sync, "_read_account", boom)
    r = em_sync.sync_positions()
    assert r["ok"] is True and r["count"] == 1     # 持仓不受影响
    assert r["account_ok"] is False and r["account"] is None


# ---------------- 需求2：启动交易界面与登录合并 ----------------

def test_ensure_trade_ready_skips_login(monkeypatch):
    """已登录时合并入口只打开界面、跳过登录（不调用 auto_login）。"""
    monkeypatch.setattr(em_client, "open_trade_ui", lambda *a, **k: ("pane", 1))
    monkeypatch.setattr(em_client, "detect_state", lambda *a, **k: "trade")
    called = {"login": False}

    def fake_auto_login():
        called["login"] = True
        return {"ok": True, "msg": ""}

    monkeypatch.setattr(em_sync, "auto_login", fake_auto_login)
    r = em_sync.ensure_trade_ready()
    assert r["ok"] is True and r["logged_in"] is True and r["already"] is True
    assert called["login"] is False                # 已登录绝不重复登录


def test_ensure_trade_ready_login_when_not(monkeypatch):
    """未登录时合并入口自动走登录流程，登录成功 logged_in=True。"""
    monkeypatch.setattr(em_client, "open_trade_ui", lambda *a, **k: ("login", 1))
    monkeypatch.setattr(em_client, "detect_state", lambda *a, **k: "login")
    monkeypatch.setattr(em_sync, "auto_login", lambda: {"ok": True, "msg": "交易登录成功"})
    r = em_sync.ensure_trade_ready()
    assert r["ok"] is True and r["logged_in"] is True and r["already"] is False
    assert r["phase"] == "trade_ready"


def test_ensure_trade_ready_autologin_disabled(monkeypatch):
    """自动登录开关关闭时：界面已打开但 logged_in=False，不算失败（ok=True）。"""
    monkeypatch.setattr(em_client, "open_trade_ui", lambda *a, **k: ("login", 1))
    monkeypatch.setattr(em_client, "detect_state", lambda *a, **k: "login")

    def raise_disabled():
        raise ValueError("自动登录未启用")

    monkeypatch.setattr(em_sync, "auto_login", raise_disabled)
    r = em_sync.ensure_trade_ready()
    assert r["ok"] is True and r["logged_in"] is False
    assert r["phase"] == "login_required"


# ---------------- 需求3：持仓自动同步配置 ----------------

def test_position_auto_sync_config():
    """开关/周期可配置并读回；周期下限 10 秒拒绝非法值；配置复原。"""
    st = em_sync.set_position_auto_sync(enabled=False, seconds=90)
    assert st["enabled"] is False and st["seconds"] == 90
    with pytest.raises(ValueError):
        em_sync.set_position_auto_sync(seconds=5)          # 小于 10 秒拒绝
    st = em_sync.set_position_auto_sync(enabled=True, seconds=60)   # 复原默认
    assert st["enabled"] is True and st["seconds"] == 60


def test_fingerprint_gate_no_reanchor_never_clicks(patched_sync):
    """reanchor=False：同页签即使缓存过期也不 click_tab（自动同步零干扰）。"""
    counters, state = patched_sync
    em_sync.sync_positions(reanchor=False)                 # 首次建立页签状态
    assert counters["click_tab"] == 1
    state["img"] = _make_img(7)                            # 真实变化 → 触发 OCR 但不点击
    em_sync.sync_positions(reanchor=False)
    assert counters["click_tab"] == 1                      # 关键：始终不再点击
