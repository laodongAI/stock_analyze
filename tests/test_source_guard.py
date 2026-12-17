# -*- coding: utf-8 -*-
"""数据源熔断 / 限速 / 渐进放量（source_guard）与接入点回归。

背景：2026-11-24 一次手动缺口回补与冷启动补数叠加，东财 12:56 起限流；各调用方
各自重试（多镜像 × retry），13 分钟内 500+ 次"连续失败放弃"，实时行情失明。
止住重试风暴后，14:07 解封，恢复原节奏 11 秒即再次被限流——所以恢复必须渐进，
且额度不够时先保实时行情（比价表），批量任务让位。
"""
import json
import threading
import time
from datetime import datetime, timedelta

import pandas as pd
import pytest
import requests

from stock_analysis import source_guard as guard

HIS, LIST = "test_eastmoney_his", "test_eastmoney_list"
TRIP = guard.TRIP_THRESHOLD
LADDER = guard.COOLDOWN_LADDER
RESET = requests.exceptions.ConnectionError(
    "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")


class FakeClock:
    """单调时钟 + 墙钟同步推进。"""

    def __init__(self):
        self.t = 1000.0
        self.wall = datetime(2026, 11, 24, 13, 0, 0)

    def mono(self):
        return self.t

    def now(self):
        return self.wall

    def advance(self, seconds):
        self.t += seconds
        self.wall += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "STATE_FILE", str(tmp_path / "guard.json"))
    guard.reset()
    c = FakeClock()
    monkeypatch.setattr(guard, "_now", c.mono)
    monkeypatch.setattr(guard, "_wall", lambda: c.wall.timestamp())

    class FakeDT(datetime):                # 保留 fromtimestamp 等真实能力，只替换 now()
        @staticmethod
        def now(tz=None):
            return c.wall

    monkeypatch.setattr(guard, "datetime", FakeDT)
    yield c
    guard.reset()


def fail(n=1, source=HIS):
    for _ in range(n):
        guard.after_request(source, exc=RESET)


def trip(clock, source=HIS):
    """熔断到第 1 级。"""
    fail(TRIP, source)
    assert guard.status()[source]["state"] == "open"


def recover(clock, source=HIS):
    """等过第 1 级冷却并让探针成功。"""
    clock.advance(LADDER[0] + 1)
    guard.before_request(source)
    guard.after_request(source)


def throttled(clock, source=HIS):
    """被真实限流的形态：探针失败一次（升到第 2 级）后再恢复。"""
    trip(clock, source)
    clock.advance(LADDER[0] + 1)
    guard.before_request(source)
    guard.after_request(source, exc=RESET)
    clock.advance(LADDER[1] + 1)
    guard.before_request(source)
    guard.after_request(source)


def in_thread(fn):
    """在独立线程里执行 fn（模拟并发调用方），返回 {value|error}。"""
    box = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive()
    return box


def cap_of(source=HIS):
    return guard.status()[source]["rate_cap"]


# ---------------- 熔断状态机 ----------------

def test_trips_only_after_threshold_and_refuses_everything(clock):
    fail(TRIP - 1)
    guard.before_request(HIS)              # 未达阈值：照常放行
    fail(1)
    st = guard.status()[HIS]
    assert st["state"] == "open" and st["rung"] == 1 and st["trips"] == 1
    assert st["cooldown_remaining"] == pytest.approx(LADDER[0])
    for _ in range(50):                    # 冷却期内一律拒绝，且计入 refused
        with pytest.raises(guard.SourceCooldownError):
            guard.before_request(HIS)
    assert guard.status()[HIS]["refused"] == 50
    assert guard.remaining(HIS) == pytest.approx(LADDER[0])


def test_any_success_resets_consecutive_count(clock):
    fail(TRIP - 1)
    guard.after_request(HIS)
    fail(TRIP - 1)
    assert guard.status()[HIS]["state"] == "closed"


def test_sources_are_independent(clock):
    trip(clock, HIS)
    guard.before_request(LIST)             # K 线服务器熔断，不连累实时列表
    guard.before_request("sina")           # 更不连累其它数据源
    for name in (LIST, "sina"):
        st = guard.status()[name]
        assert st["state"] == "closed" and st["allowed"] == 1


def test_cooldown_then_single_probe_recovers_and_fires_hooks(clock):
    seen = []
    guard.on_recover(lambda: seen.append(1))
    trip(clock)
    with pytest.raises(guard.SourceCooldownError):
        guard.before_request(HIS)
    clock.advance(LADDER[0] + 1)
    guard.before_request(HIS)              # 冷却结束：本次调用成为探针
    assert guard.status()[HIS]["state"] == "half_open"
    other = in_thread(lambda: guard.before_request(HIS))  # 探针返回前并发调用一律拒绝
    assert isinstance(other.get("error"), guard.SourceCooldownError)
    guard.after_request(HIS)               # 探针成功
    st = guard.status()[HIS]
    assert st["state"] == "closed" and seen == [1] and st["recovered_at"] is not None
    clock.advance(1.0)                     # 桶从空开始：恢复后第一秒内只有探针那一次额度
    assert in_thread(lambda: guard.before_request(HIS)).get("value") is None  # 之后并发放行



def test_explicit_http_throttle_recovers_at_slow_rate(clock):
    guard.block_source(HIS, 60, "HTTP 429")
    assert guard.status()[HIS]["state"] == "open"
    clock.advance(61)
    guard.before_request(HIS)              # 单探针
    guard.after_request(HIS)               # 明确限流后应从低速恢复
    assert guard.status()[HIS]["rate_cap"] == guard.RECOVERY_START_RATE



def test_explicit_retry_after_is_not_shortened(clock):
    guard.block_source(HIS, 3600, "HTTP 429 Retry-After")
    assert guard.remaining(HIS) == pytest.approx(3600.0)


def test_failed_probe_escalates_through_ladder_and_caps(clock):
    trip(clock)
    for rung, cooldown in enumerate(LADDER, start=1):
        st = guard.status()[HIS]
        assert st["state"] == "open" and st["rung"] == rung, st
        assert guard.remaining(HIS) == pytest.approx(cooldown)
        clock.advance(cooldown + 1)
        guard.before_request(HIS)          # 探针
        guard.after_request(HIS, exc=RESET)  # 探针失败 → 升一级
    for _ in range(3):                     # 顶级封顶，不再增长
        clock.advance(LADDER[-1] + 1)
        guard.before_request(HIS)
        guard.after_request(HIS, exc=RESET)
    assert guard.status()[HIS]["rung"] == len(LADDER)
    assert guard.remaining(HIS) == pytest.approx(LADDER[-1])


def test_retrip_soon_after_recovery_escalates_but_healthy_period_resets(clock):
    trip(clock)
    recover(clock)
    fail(TRIP)                             # 恢复后立刻再熔断 → 第 2 级
    assert guard.status()[HIS]["rung"] == 2
    clock.advance(LADDER[1] + 1)
    guard.before_request(HIS)
    guard.after_request(HIS)
    clock.advance(guard.FRAGILE_AFTER_RECOVERY + 1)   # 稳定足够久 → 回到第 1 级
    fail(TRIP)
    assert guard.status()[HIS]["rung"] == 1


def test_late_failures_after_trip_do_not_retrigger_or_escalate(clock):
    fail(TRIP - 1)
    guard.after_request(HIS)               # 一个成功把计数清零后，再来 5 次失败
    fail(TRIP)
    assert guard.status()[HIS]["rung"] == 1
    fail(20)                               # 熔断前已在途的请求陆续失败
    st = guard.status()[HIS]
    assert st["state"] == "open" and st["trips"] == 1 and st["rung"] == 1


def test_straggler_cannot_decide_for_the_probe(clock):
    trip(clock)
    clock.advance(LADDER[0] + 1)
    guard.before_request(HIS)              # 主线程成为探针，保持"在途"
    in_thread(lambda: guard.after_request(HIS))           # 迟到的成功不能替探针恢复
    assert guard.status()[HIS]["state"] == "half_open"
    still = in_thread(lambda: guard.before_request(HIS))
    assert isinstance(still.get("error"), guard.SourceCooldownError)  # 占位没被清
    in_thread(lambda: guard.after_request(HIS, exc=RESET))  # 迟到的失败不能升级冷却
    assert guard.status()[HIS]["rung"] == 1
    guard.after_request(HIS)               # 只有探针自己的结果才算数
    assert guard.status()[HIS]["state"] == "closed"


def test_late_success_during_cooldown_does_not_reopen_early(clock):
    trip(clock)
    guard.after_request(HIS)               # 熔断后才返回的成功响应
    assert guard.status()[HIS]["state"] == "open"
    with pytest.raises(guard.SourceCooldownError):
        guard.before_request(HIS)


def test_stuck_probe_is_released_after_timeout(clock):
    trip(clock)
    clock.advance(LADDER[0] + 1)
    guard.before_request(HIS)              # 探针线程此后"失联"
    clock.advance(guard.PROBE_STUCK_AFTER + 1)
    in_thread(lambda: guard.before_request(HIS))         # 放行新探针，不会永久拒绝


# ---------------- 渐进放量与优先级 ----------------

def test_never_tripped_source_is_not_rate_limited(clock):
    for _ in range(200):
        guard.before_request(HIS)
    assert cap_of() is None and not guard.constrained(HIS)


def test_transient_trip_recovers_at_higher_start_rate(clock, monkeypatch):
    slept = []
    monkeypatch.setattr(guard.time, "sleep", slept.append)
    trip(clock)                            # 可能只是瞬时抖动：没发生过探针失败
    recover(clock)
    assert cap_of(HIS) == guard.TRANSIENT_START_RATE and guard.constrained(HIS)
    clock.advance(1.0)                     # 桶从空开始，先回补一秒额度
    for _ in range(int(guard.TRANSIENT_START_RATE)):
        guard.before_request(HIS, guard.BULK)           # 桶里一秒的额度，先到先得
    with pytest.raises(guard.SourceBusyError):
        guard.before_request(HIS, guard.BULK)           # 额度用完：批量任务立即让位
    guard.before_request(HIS, guard.CRITICAL)           # 实时行情排队等下一枚
    assert slept == [pytest.approx(1.0 / guard.TRANSIENT_START_RATE)]


def test_real_throttle_recovers_slowly_and_critical_goes_first(clock, monkeypatch):
    slept = []
    monkeypatch.setattr(guard.time, "sleep", slept.append)
    throttled(clock)
    assert cap_of(HIS) == guard.RECOVERY_START_RATE
    clock.advance(1.0)                     # 桶从空开始，先回补一秒额度
    guard.before_request(HIS, guard.CRITICAL)           # 第一枚给实时行情
    with pytest.raises(guard.SourceBusyError):
        guard.before_request(HIS, guard.NORMAL)         # 扫描器/模拟盘让位
    with pytest.raises(guard.SourceBusyError):
        guard.before_request(HIS, guard.BULK)           # 批量同步让位
    guard.before_request(HIS, guard.CRITICAL)           # 第二个实时行情请求排队 1 秒
    assert slept == [pytest.approx(1.0)]
    clock.advance(2.0)                                   # 额度回补后正常请求恢复放行
    guard.before_request(HIS, guard.NORMAL)
    assert len(slept) == 1


def test_critical_wait_is_bounded(clock, monkeypatch):
    slept = []
    monkeypatch.setattr(guard.time, "sleep", slept.append)
    throttled(clock)
    clock.advance(1.0)
    guard.before_request(HIS, guard.CRITICAL)           # 用掉唯一的额度
    for i in range(int(guard.CRITICAL_MAX_WAIT)):       # 后续 critical 依次排队 1..10 秒
        guard.before_request(HIS, guard.CRITICAL)
        assert slept[-1] == pytest.approx(i + 1)
    with pytest.raises(guard.SourceBusyError):          # 超过排队上限：按让位处理
        guard.before_request(HIS, guard.CRITICAL)
    assert len(slept) == int(guard.CRITICAL_MAX_WAIT)


def test_rate_grows_step_by_step_until_unlimited(clock):
    throttled(clock)
    seen = [cap_of(HIS)]
    expected = guard.RECOVERY_START_RATE
    for _ in range(7):                    # 1 × 1.5^7 ≈ 17 > 16：约 5.25 分钟放开
        clock.advance(guard.RAMP_STEP_SECONDS)
        expected *= guard.RATE_GROWTH
        guard.before_request(HIS, guard.NORMAL)
        seen.append(cap_of(HIS))
    assert [round(x, 2) if x else None for x in seen[1:-1]] == \
        [1.5, 2.25, 3.38, 5.06, 7.59, 11.39]
    assert seen[-1] is None and not guard.constrained(HIS)


def test_rate_does_not_grow_within_a_step(clock):
    throttled(clock)
    clock.advance(guard.RAMP_STEP_SECONDS - 1)
    guard.before_request(HIS, guard.NORMAL)
    assert cap_of(HIS) == guard.RECOVERY_START_RATE


def test_retrip_during_ramp_halves_next_start_rate(clock):
    throttled(clock)
    assert cap_of(HIS) == guard.RECOVERY_START_RATE
    fail(TRIP)                             # 放量途中再次被拒
    clock.advance(guard.remaining(HIS) + 1)
    guard.before_request(HIS)
    guard.after_request(HIS)
    assert cap_of(HIS) == pytest.approx(guard.RECOVERY_START_RATE / 2)
    fail(TRIP)                             # 又被拒：再减半
    clock.advance(guard.remaining(HIS) + 1)
    guard.before_request(HIS)
    guard.after_request(HIS)
    assert cap_of(HIS) == pytest.approx(guard.RECOVERY_START_RATE / 4)


def test_start_rate_floor(clock):
    throttled(clock)
    for _ in range(6):                     # 反复被拒也不会降到无法工作
        fail(TRIP)
        clock.advance(guard.remaining(HIS) + 1)
        guard.before_request(HIS)
        guard.after_request(HIS)
    assert cap_of(HIS) == pytest.approx(guard.RATE_FLOOR)


# ---------------- 落盘：重启不能绕过冷却 ----------------

def test_cooldown_survives_restart(clock):
    fail(TRIP)
    with open(guard.STATE_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    assert saved[HIS]["state"] == "open" and saved[HIS]["rung"] == 0
    guard._sources.clear()                 # 模拟进程重启：只清内存，不动落盘文件
    guard._restore()
    assert guard.status()[HIS]["state"] == "open"
    assert 80 < guard.remaining(HIS) <= LADDER[0]      # 剩余冷却时间被续上
    with pytest.raises(guard.SourceCooldownError):
        guard.before_request(HIS)


def test_expired_cooldown_is_not_restored_as_open(clock):
    fail(TRIP)
    with open(guard.STATE_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    saved[HIS]["deadline"] = clock.wall.timestamp() - 1
    with open(guard.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(saved, f)
    guard._sources.clear()
    guard._restore()
    assert guard.status()[HIS]["state"] == "closed"
    assert guard.status()[HIS]["rung"] == 1             # 熔断级别保留：再熔断会升级


def test_restart_right_after_recovery_keeps_ramp(clock):
    throttled(clock)
    assert guard.constrained(HIS)          # 被真实限流过：恢复后处于渐进放量
    guard._sources.clear()                 # 立刻重启
    guard._restore()
    assert guard.constrained(HIS)
    assert cap_of(HIS) == pytest.approx(guard.RECOVERY_START_RATE)
    with pytest.raises(guard.SourceBusyError):
        guard.before_request(HIS, guard.BULK)   # 桶从空开始：批量任务仍要让位


def test_healthy_source_writes_no_state_file(clock):
    import os
    guard.before_request(HIS)
    guard.after_request(HIS)
    assert not os.path.exists(guard.STATE_FILE)   # 从没熔断过：无需落盘


# ---------------- 接入点 ----------------

def test_em_get_json_routes_list_and_kline_to_separate_breakers(clock, monkeypatch):
    from stock_analysis import data, http

    calls = []

    def always_reset(url, **kwargs):
        if "/__test__/" in url:
            calls.append(url)
        raise RESET

    monkeypatch.setattr(http, "http_get", always_reset)
    with pytest.raises(requests.exceptions.ConnectionError):
        data.em_get_json("/__test__/clist", {}, hosts=data.EM_LIST_HOSTS, source=LIST)
    assert len(calls) == len(data.EM_LIST_HOSTS)   # 每个镜像一次，未达阈值
    with pytest.raises(guard.SourceCooldownError):
        data.em_get_json("/__test__/clist", {}, hosts=data.EM_LIST_HOSTS, source=LIST)
    assert len(calls) == TRIP               # 第 5 次失败熔断
    assert guard.status()[LIST]["state"] == "open"
    # K 线那一路完全没被碰过：连状态条目都没生成
    assert guard.status().get(HIS, {}).get("state", "closed") == "closed"
    assert HIS not in guard.status()
    assert all("push2.eastmoney.com" in u for u in calls)
    calls.clear()
    with pytest.raises(guard.SourceCooldownError):
        data.em_get_json("/__test__/clist", {}, hosts=data.EM_LIST_HOSTS, source=LIST)
    assert calls == []                      # 列表这一路熔断后一个包都不发
    with pytest.raises(requests.exceptions.ConnectionError):
        data.em_get_json("/__test__/kline", {}, hosts=("h1",), source=HIS)
    assert len(calls) == 1                  # K 线那一路不受连累


def test_em_get_json_makes_no_http_call_while_open(clock, monkeypatch):
    from stock_analysis import data, http

    calls = []

    def never_called(url, **kwargs):
        calls.append(url)
        raise RESET

    monkeypatch.setattr(http, "http_get", never_called)
    trip(clock)
    with pytest.raises(guard.SourceCooldownError):
        data.em_get_json("/__test__/kline", {}, source=HIS)
    assert calls == []


def test_em_get_json_stops_trying_mirrors_once_tripped(clock, monkeypatch):
    from stock_analysis import data, http

    calls = []

    def always_reset(url, **kwargs):
        if url.endswith("/x"):
            calls.append(url)
        raise RESET

    monkeypatch.setattr(http, "http_get", always_reset)
    with pytest.raises(requests.exceptions.ConnectionError):
        data.em_get_json("/x", {}, hosts=("h1", "h2", "h3", "h4"), source=HIS)
    assert len(calls) == 4                  # 首次调用：4 个镜像各试一次（未达阈值）
    with pytest.raises(guard.SourceCooldownError):
        data.em_get_json("/x", {}, hosts=("h1", "h2", "h3", "h4"), source=HIS)
    assert len(calls) == TRIP               # 第 5 次失败即熔断，后 3 个镜像不再尝试


def test_em_get_json_success_on_mirror_keeps_circuit_closed(clock, monkeypatch):
    from stock_analysis import data, http

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"klines": ["2026-11-24 09:35,1,2,1.5,1.2,10"]}}

    def main_reset_mirrors_ok(url, **kwargs):
        if "//push2his.eastmoney.com/" in url:
            raise RESET
        return Resp()

    monkeypatch.setattr(http, "http_get", main_reset_mirrors_ok)
    for _ in range(20):                     # 主站偶发重置、镜像正常：不得误熔断
        assert data.em_get_json("/x", {}, source=HIS)["data"]
    assert guard.status()[HIS]["state"] == "closed"


def test_em_get_json_refuses_low_priority_when_constrained(clock, monkeypatch):
    from stock_analysis import data, http

    def ok(url, **kwargs):
        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"data": {}}
        return Resp()

    monkeypatch.setattr(http, "http_get", ok)
    throttled(clock)
    clock.advance(1.0)                     # 桶从空开始，先回补一秒额度
    data.em_get_json("/x", {}, priority=guard.CRITICAL, source=HIS)   # 唯一额度给高优先级
    with pytest.raises(guard.SourceBusyError):
        data.em_get_json("/x", {}, priority=guard.BULK, source=HIS)   # 批量让位，不发请求


def test_retry_call_reraises_unavailable_without_retry_or_sleep(clock, monkeypatch):
    from stock_analysis import data

    tries = []

    def fn():
        tries.append(1)
        return "ok"

    monkeypatch.setattr(data, "_call_bounded", lambda f: f())
    slept = []
    monkeypatch.setattr(data.time, "sleep", slept.append)
    trip(clock)
    with pytest.raises(guard.SourceCooldownError):
        data.retry_call(fn, tries=5, source=HIS)
    assert tries == [] and slept == []      # 既不执行，也不等待重试


def test_retry_call_with_source_trips_and_falls_back(clock, monkeypatch):
    from stock_analysis import data

    calls = []

    def flaky():
        calls.append(1)
        raise RESET

    monkeypatch.setattr(data, "_call_bounded", lambda f: f())
    monkeypatch.setattr(data.time, "sleep", lambda s: None)
    monkeypatch.setattr(data, "ensure_akshare_patch", lambda: None)
    with pytest.raises(requests.exceptions.ConnectionError):
        data.retry_call(flaky, tries=3, source=HIS)
    with pytest.raises(guard.SourceCooldownError):
        data.retry_call(flaky, tries=3, source=HIS)
    assert len(calls) == TRIP               # 第 5 次失败熔断，之后的尝试不再执行


def test_retry_call_bulk_yields_when_constrained(clock, monkeypatch):
    from stock_analysis import data

    monkeypatch.setattr(data, "_call_bounded", lambda f: f())
    monkeypatch.setattr(data, "ensure_akshare_patch", lambda: None)
    throttled(clock)
    clock.advance(1.0)                     # 桶从空开始，先回补一秒额度
    guard.before_request(HIS, guard.CRITICAL)
    with pytest.raises(guard.SourceBusyError):
        data.retry_call(lambda: "x", tries=3, source=HIS, priority=guard.BULK)


def test_retry_call_without_source_is_not_gated(clock, monkeypatch):
    from stock_analysis import data

    trip(clock)

    def sina():
        return "sina"

    monkeypatch.setattr(data, "_call_bounded", lambda f: f())
    monkeypatch.setattr(data, "ensure_akshare_patch", lambda: None)
    assert data.retry_call(sina) == "sina"  # 新浪等其它数据源不受东财熔断影响


def test_bond_minute_skips_akshare_eastmoney_when_unavailable_and_uses_sina(clock, monkeypatch):
    from stock_analysis import bonds, sina_source, tencent_source

    fallbacks = []

    def em_kline_unavailable(*a, **k):
        raise guard.SourceCooldownError(HIS, 42)

    monkeypatch.setattr(bonds, "em_kline", em_kline_unavailable)
    monkeypatch.setattr(bonds, "_ak_bond_api",
                        lambda *a: (lambda **k: fallbacks.append(k)))
    monkeypatch.setattr(bonds, "accumulate_minute",
                        lambda asset, code, period, window, **k: window("20261124", "20261124"))
    sina_calls = []
    monkeypatch.setattr(sina_source, "minute_window",
                        lambda *a: sina_calls.append(a) or pd.DataFrame())
    # 2026-12-14 起新浪之后还有腾讯第三源：测试里同样失败才能触发"全部失败"
    tencent_calls = []
    monkeypatch.setattr(tencent_source, "minute_window",
                        lambda *a: tencent_calls.append(a) or pd.DataFrame())
    with pytest.raises(RuntimeError, match="所有数据源均失败"):
        bonds.fetch_bond_minute("127080", "5")
    assert fallbacks == []   # 不打东财的 akshare 接口，直接改走新浪；新浪空数据也不能伪装成功
    assert sina_calls == [("bond", "sz127080", 5, "20261124", "20261124")]
    # 腾讯收到与新浪一致的窗口参数（接口同构验证）
    assert tencent_calls and tencent_calls[0][1] == "sz127080"


def test_comparison_is_fetched_as_critical(clock, monkeypatch):
    from stock_analysis import bonds

    priorities = []

    def fake_em_get_json(path, params, hosts=None, timeout=15.0, priority=None):
        priorities.append(priority)
        diff = ([{"f12": "127080", "f14": "测试", "f2": 1, "f3": 0, "f5": 1, "f6": 1, "f15": 1,
                  "f16": 1, "f17": 1, "f229": 1, "f230": 0, "f232": "600000", "f234": "正股",
                  "f235": 1, "f236": 1, "f237": 1}] if len(priorities) == 1 else [])
        return {"data": {"diff": diff}}

    monkeypatch.setattr(bonds, "em_get_json", fake_em_get_json)
    monkeypatch.setattr(bonds, "_ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(bonds, "MIN_COMPARISON_ROWS", 1)  # 本用例用一条模拟数据验证优先级
    df = bonds.fetch_comparison(force=True)
    assert len(df) == 1 and priorities and set(priorities) == {guard.CRITICAL}


def test_busy_refusal_uses_short_backoff_not_full_cooldown(clock, monkeypatch):
    from stock_analysis import data, store

    local = pd.DataFrame({"datetime": pd.to_datetime(["2026-11-23 14:55:00"]),
                          "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
                          "volume": [1.0], "date": pd.to_datetime(["2026-11-23"])})
    class _LocalBars:
        def load_minute_page(self, asset, code, period, before=None, limit=501, inclusive=False):
            return local.copy()

        def merge_minute(self, asset, code, period, frame):
            return len(frame)

    monkeypatch.setattr(store, "_get_market_bar_repository", lambda: _LocalBars())
    monkeypatch.setattr(store, "ttl", lambda key, seconds, fn, **kw: fn())
    monkeypatch.setattr(store, "is_trading_time", lambda now=None: True)
    data._get_market_data_services(force=True)
    calls = []

    def window(beg, end):
        calls.append(1)
        raise guard.SourceBusyError(HIS, 0.5)

    data._gap_cooldown.clear()
    out = data.accumulate_minute("bond", "127080", "5", window)
    assert len(out) == 1 and calls == [1]   # 让位时读本地，不报错
    key = ("bond", "127080", "5")
    left = data.GAP_COOLDOWN_SEC - (time.monotonic() - data._gap_cooldown[key])
    assert left <= data.BUSY_RETRY_SEC + 0.5  # 几秒后就重试，而不是 5 分钟

    def window_down(beg, end):
        raise RESET

    data._gap_cooldown.pop(key)
    data.accumulate_minute("bond", "127080", "5", window_down)
    left = data.GAP_COOLDOWN_SEC - (time.monotonic() - data._gap_cooldown[key])
    assert left > data.GAP_COOLDOWN_SEC - 1  # 真失败仍然是完整冷却
    data._gap_cooldown.clear()


def test_status_and_reset_shape(clock):
    guard.before_request(HIS)
    st = guard.status()[HIS]
    assert {"label", "state", "cooldown_remaining", "rung", "rungs", "rate_cap",
            "consecutive_failures", "trips", "allowed", "refused", "last_error",
            "last_trip_at", "recovered_at"} <= set(st)
    assert st["state"] == "closed" and st["allowed"] == 1 and st["rung"] == 0
    guard.reset()
    assert guard.status() == {} and guard.remaining(HIS) == 0.0
