# -*- coding: utf-8 -*-
"""数据源熔断、限速与恢复放量（2026-11-24）：保护东财 push2 / push2his 行情接口。

为什么必须有：东财对单 IP 限流的表现是直接重置连接（RemoteDisconnected），官方口径是
"等待期间继续调用会延长限流，反复触发需 40 分钟以上"。原有保护全部按「单券×周期」
各自冷却——几百个 key 互不相干，再叠加多镜像回退（4 主机）与 retry_call（3 次），
一次失败最多 12 次连接尝试。2026-11-24 一次手动缺口回补与冷启动补数叠加，
12:56 触发限流，开盘后 13 分钟内 500+ 次"连续失败放弃"，实时行情全程失明。

三道闸（每个数据源一份状态，彼此独立）：

1. 熔断——止住重试风暴
   closed ──全局连续 TRIP_THRESHOLD 次请求失败──▶ open（冷却期内一个请求都不发）
   open ──冷却结束──▶ half_open（每次只放行一个探针，其余照旧拒绝）
   half_open ──探针成功──▶ closed（进入第 3 道闸的渐进放量）
   half_open ──探针失败──▶ open（冷却时长升一级）
   冷却阶梯 90s → 240s → 420s → 900s → 1800s，对应东财"首次约 5 分钟、反复触发 40 分钟+"。

2. 优先级——额度不够时先保实时行情
   critical：比价表（实时行情总入口，喂 tick / 预警 / 止损监控）
   normal  ：扫描器、T+0、模拟盘、看图取数（默认）
   bulk    ：批量同步、缺口回补
   仅在"受限"状态下生效：令牌桶里没有额度时，critical 排队等，其余立即让位
   （抛 SourceBusyError，调用方退回本地沉淀）。不受限时三类一视同仁。

3. 渐进放量——解封后不能立刻恢复原节奏
   2026-11-24 实测：13:54 停止请求后 14:07 解封，恢复原节奏 11 秒即再次被限流。
   故恢复后先压到 RECOVERY_START_RATE，每 RAMP_STEP_SECONDS 无故障放大 RATE_GROWTH 倍，
   约 5 分钟放到 RATE_UNLIMITED 后解除限制；放量途中再被拒，下次起点减半。

状态落盘（STATE_FILE）：重启不能绕过冷却——否则"重启一次"就等于再冲击数据源一次。

用法：只包住真实网络请求本身——
    before_request(source, priority)   # 不可用时抛 SourceUnavailableError 的子类
    ...发起请求...
    after_request(source)              # 成功
    after_request(source, exc)         # 失败
"请求成功但无数据"之类的业务异常在请求返回之后才产生，不计入失败。
"""
import json
import math
import os
from pathlib import Path
import threading
import time
from datetime import datetime

from infrastructure.observability.logging import get_logger

log = get_logger("source_guard")

CACHE_DIR = str(Path(__file__).resolve().parents[3] / "data_cache")
DEFAULT_STATE_FILE = os.path.join(CACHE_DIR, "source_guard.json")
STATE_FILE = DEFAULT_STATE_FILE

# 东财两组服务器限流彼此独立：K 线被封不该连累实时行情
EAST_LIST = "eastmoney_list"     # push2.eastmoney.com：比价表 / 快照 / 清单（clist、ulist）
EAST_HIS = "eastmoney_his"       # push2his.eastmoney.com：历史 K 线 / 分时
EASTMONEY = EAST_HIS             # akshare 的东财 K 线类接口与之同源
EAST_DC = "eastmoney_dc"         # datacenter-web.eastmoney.com：报表/公告类数据中心（与行情限流彼此独立）
SINA = "sina"                    # 新浪财经：东财被封时的备用源（见 sina_source）
TENCENT = "tencent"              # 腾讯行情（qt.gtimg.cn / ifzq.gtimg.cn）：第三路备用源（见 tencent_source）
SOURCE_LABELS = {EAST_LIST: "东财·实时列表", EAST_HIS: "东财·历史K线", EAST_DC: "东财·数据中心",
                 SINA: "新浪财经", TENCENT: "腾讯行情"}

CRITICAL, NORMAL, BULK = "critical", "normal", "bulk"

TRIP_THRESHOLD = 5                 # 全局连续失败达到该次数 → 熔断（跨线程、跨镜像累计）
COOLDOWN_LADDER = (90.0, 240.0, 420.0, 900.0, 1800.0)
FRAGILE_AFTER_RECOVERY = 300.0     # 恢复后不足该秒数再熔断 → 升一级
HEALTHY_RESET = 1800.0             # 距上次熔断超过该秒数 → 视为新事件，回到首级
PROBE_STUCK_AFTER = 60.0           # 探针超过该秒数未返回（线程被杀等）视为失效，放行新探针

RECOVERY_START_RATE = 1.0          # 被真实限流后恢复的起始速率（次/秒）
TRANSIENT_START_RATE = 4.0         # 仅首次（可能是瞬时抖动）熔断后恢复的起始速率
RATE_GROWTH = 1.5                  # 每个放量和台阶无故障放大的倍数
RAMP_STEP_SECONDS = 45.0
RATE_UNLIMITED = 16.0              # 放大到该速率即解除限制（1 → 16 约 5 分钟）
RATE_FLOOR = 0.25                  # 放量途中反复被拒时，起始速率的下限
CRITICAL_MAX_WAIT = 10.0           # 受限时 critical 最多排队秒数，超过则按让位处理
RAMP_RESTORE_WINDOW = 600.0        # 重启前多久内刚恢复 → 重启后仍按受限起步

_lock = threading.RLock()
_sources: dict[str, "_Source"] = {}
_recover_hooks: list = []


class SourceUnavailableError(RuntimeError):
    """数据源当前不可用：本次调用没有发起任何网络请求，调用方应退回本地数据。"""

    def __init__(self, source: str, retry_in: float, message: str):
        self.source = source
        self.retry_in = max(0.0, retry_in)
        super().__init__(message)


class SourceCooldownError(SourceUnavailableError):
    """熔断冷却中 / 等待探针结果。"""

    def __init__(self, source: str, retry_in: float):
        super().__init__(source, retry_in,
                         f"数据源 {source} 熔断冷却中，约 {retry_in:.0f} 秒后重试"
                         f"（本次未发起网络请求）")


class SourceBusyError(SourceUnavailableError):
    """恢复限速中：额度让给更高优先级（实时行情）的请求。"""

    def __init__(self, source: str, retry_in: float):
        super().__init__(source, retry_in,
                         f"数据源 {source} 恢复限速中，本次让位（未发起网络请求）")


class _Source:
    def __init__(self) -> None:
        self.state = "closed"             # closed / open / half_open
        self.open_until = 0.0             # monotonic
        self.probing = False
        self.probe_started = 0.0
        self.probe_thread = 0
        self.consecutive_failures = 0
        self.last_error = ""
        self.rung = 0                     # 0 起，对应 COOLDOWN_LADDER 下标
        self.last_trip_at: datetime | None = None
        self.recovered_at: datetime | None = None
        self.trips = 0
        self.allowed = 0
        self.refused = 0
        # 渐进放量：cap 为 None 表示不受限
        self.cap: float | None = None
        self.floor_rate = RECOVERY_START_RATE
        self.slow_recovery = False
        self.tokens = 0.0
        self.last_refill = 0.0
        self.next_step_at = 0.0


def _now() -> float:
    """单调时钟（集中一处，便于测试注入固定时间）。"""
    return time.monotonic()


def _wall() -> float:
    """墙钟纪元秒：只用于落盘/恢复（冷却截止时间要跨进程生效，不能用单调时钟）。"""
    return time.time()


def _get(source: str) -> _Source:
    st = _sources.get(source)
    if st is None:
        st = _sources[source] = _Source()
    return st


# ---------------- 落盘 ----------------

def _persist_locked() -> None:
    """把熔断级别、冷却截止时间与放量起点写盘（调用方持锁）。失败只告警。"""
    try:
        data = {}
        for name, st in _sources.items():
            if st.trips == 0 and st.cap is None:
                continue
            remaining = max(0.0, st.open_until - _now()) if st.state == "open" else 0.0
            data[name] = {
                "state": st.state, "deadline": _wall() + remaining,
                "rung": st.rung, "trips": st.trips, "floor_rate": st.floor_rate,
                "slow_recovery": st.slow_recovery,
                "last_trip": st.last_trip_at.timestamp() if st.last_trip_at else None,
                "recovered": st.recovered_at.timestamp() if st.recovered_at else None,
            }
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception as exc:        # noqa: BLE001 - 落盘失败不影响内存态
        log.warning("数据源熔断状态写盘失败：%s", exc)


def _restore() -> None:
    """进程启动时恢复上次的熔断状态：重启不能绕过冷却。"""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as exc:        # noqa: BLE001 - 文件损坏按无状态处理
        log.warning("数据源熔断状态文件无法读取，按未熔断启动：%s", exc)
        return
    now_wall, mono = _wall(), _now()
    for name, d in data.items():
        if not isinstance(d, dict):
            continue
        st = _get(name)
        st.rung = int(d.get("rung") or 0)
        st.trips = int(d.get("trips") or 0)
        st.floor_rate = max(RATE_FLOOR, float(d.get("floor_rate") or RECOVERY_START_RATE))
        st.slow_recovery = bool(d.get("slow_recovery", False))
        if d.get("last_trip"):
            st.last_trip_at = datetime.fromtimestamp(float(d["last_trip"]))
        remaining = float(d.get("deadline") or 0) - now_wall
        recovered_ts = float(d["recovered"]) if d.get("recovered") else None
        if d.get("state") == "open" and remaining > 0:
            st.state = "open"
            st.open_until = mono + remaining
            log.warning("%s 处于熔断冷却（重启前遗留），约 %.0f 秒后探测",
                        SOURCE_LABELS.get(name, name), remaining)
        elif (d.get("state") == "closed" and recovered_ts is not None
              and 0 <= now_wall - recovered_ts < RAMP_RESTORE_WINDOW):
            # 刚恢复就重启：接着按受限起步，不能借重启跳过渐进放量
            st.recovered_at = datetime.fromtimestamp(recovered_ts)
            st.cap = st.floor_rate
            st.tokens = 0.0
            st.last_refill = mono
            st.next_step_at = mono + RAMP_STEP_SECONDS
            log.info("%s 重启前刚从熔断恢复，继续渐进放量（起始 %.1f 次/秒）",
                     SOURCE_LABELS.get(name, name), st.cap)


# ---------------- 状态迁移 ----------------

def _trip(st: _Source, source: str, exc: BaseException, probe_failed: bool) -> None:
    wall = datetime.now()
    fragile = (st.recovered_at is not None
               and (wall - st.recovered_at).total_seconds() < FRAGILE_AFTER_RECOVERY)
    fresh = (st.last_trip_at is None
             or (wall - st.last_trip_at).total_seconds() >= HEALTHY_RESET)
    if probe_failed or fragile:
        st.rung = min(st.rung + 1, len(COOLDOWN_LADDER) - 1)
    else:
        st.rung = 0
        st.floor_rate = RECOVERY_START_RATE
    if st.cap is not None and not probe_failed:
        # 渐进放量途中再次被拒：起点仍偏高，下次恢复的起点减半
        st.floor_rate = max(RATE_FLOOR, st.floor_rate / 2.0)
    st.state = "open"
    st.open_until = _now() + COOLDOWN_LADDER[st.rung]
    st.probing = False
    st.cap = None
    st.last_trip_at = wall
    st.trips += 1
    label = SOURCE_LABELS.get(source, source)
    log.warning("%s 熔断（第 %d 次，第 %d/%d 级）：%s；冷却 %.0f 秒内不发起任何请求，"
                "之后单探针探测恢复，恢复后从 %.1f 次/秒渐进放量",
                label, st.trips, st.rung + 1, len(COOLDOWN_LADDER), st.last_error,
                COOLDOWN_LADDER[st.rung], st.floor_rate)
    _persist_locked()


def _refill(st: _Source, now: float) -> None:
    capacity = max(1.0, st.cap)
    st.tokens = min(capacity, st.tokens + (now - st.last_refill) * st.cap)
    st.last_refill = now


def _step_up_if_due(st: _Source, source: str, now: float) -> None:
    """放量：每个台阶到期且期间没再熔断 → 放大；达到 RATE_UNLIMITED 即解除限制。"""
    if now < st.next_step_at:
        return
    st.cap *= RATE_GROWTH
    st.next_step_at = now + RAMP_STEP_SECONDS
    if st.cap >= RATE_UNLIMITED:
        st.cap = None
        log.info("%s 渐进放量完成，限速解除", SOURCE_LABELS.get(source, source))


def before_request(source: str = EAST_HIS, priority: str = NORMAL) -> None:
    """发起网络请求前调用。

    熔断冷却中抛 SourceCooldownError；受限且无额度时非 critical 抛 SourceBusyError；
    critical 无额度则原地排队（不超过 CRITICAL_MAX_WAIT）。
    """
    wait = 0.0
    with _lock:
        st = _get(source)
        now = _now()
        if st.state == "open":
            if now < st.open_until:
                st.refused += 1
                raise SourceCooldownError(source, st.open_until - now)
            st.state = "half_open"       # 冷却结束：转入半开，此后只放行探针
            log.info("%s 冷却结束，进入半开探测", SOURCE_LABELS.get(source, source))
        if st.state == "half_open":
            if st.probing and now - st.probe_started < PROBE_STUCK_AFTER:
                st.refused += 1
                raise SourceCooldownError(source, 5.0)
            st.probing = True           # 本次调用即探针：它返回前其余并发调用一律拒绝
            st.probe_started = now
            st.probe_thread = threading.get_ident()
            st.allowed += 1
            return
        if st.cap is not None:          # 受限：令牌桶限速
            _step_up_if_due(st, source, now)
        if st.cap is not None:
            _refill(st, now)
            if st.tokens >= 1.0:
                st.tokens -= 1.0
            elif priority == CRITICAL:
                wait = (1.0 - st.tokens) / st.cap
                if wait > CRITICAL_MAX_WAIT:
                    st.refused += 1
                    raise SourceBusyError(source, wait)
                st.tokens -= 1.0        # 预占：后来的请求按剩余额度排在自己后面
            else:
                st.refused += 1
                raise SourceBusyError(source, (1.0 - st.tokens) / st.cap)
        st.allowed += 1
    if wait > 0:
        time.sleep(wait)


def after_request(source: str = EAST_HIS, exc: BaseException | None = None) -> None:
    """网络请求返回后调用：成功传 None，失败传异常。"""
    hooks: list = []
    with _lock:
        st = _get(source)
        # 半开态只认探针线程的结果：熔断前已在途的请求此刻才陆续返回，
        # 不能替探针下结论，也不能把探针占用位清掉（否则会放出第二个探针）
        is_probe = (st.state == "half_open" and st.probing
                    and threading.get_ident() == st.probe_thread)
        if is_probe:
            st.probing = False
        if exc is None:
            st.consecutive_failures = 0
            if is_probe:
                now = _now()
                st.state = "closed"
                st.recovered_at = datetime.now()
                # 被真实限流过（探针失败过）才需要从低速起步；单次抖动从较高速率起步
                st.cap = (st.floor_rate if st.slow_recovery or st.rung > 0
                          else TRANSIENT_START_RATE)
                st.slow_recovery = False
                st.tokens = 0.0
                st.last_refill = now
                st.next_step_at = now + RAMP_STEP_SECONDS
                log.info("%s 探针成功，熔断恢复；从 %.1f 次/秒渐进放量（每 %.0f 秒 ×%.1f）",
                         SOURCE_LABELS.get(source, source), st.cap, RAMP_STEP_SECONDS,
                         RATE_GROWTH)
                hooks = list(_recover_hooks)
                _persist_locked()
        else:
            st.consecutive_failures += 1
            st.last_error = f"{type(exc).__name__}: {exc}"[:200]
            # open 态只累加不重触发：在途请求的迟到失败不算"再次熔断"，不升级
            if is_probe or (st.state == "closed"
                            and st.consecutive_failures >= TRIP_THRESHOLD):
                _trip(st, source, exc, probe_failed=is_probe)
    for hook in hooks:                  # 锁外执行：恢复后清理各处"失败冷却"状态
        try:
            hook()
        except Exception as exc:        # noqa: BLE001 - 钩子失败不影响恢复
            log.warning("数据源恢复钩子失败：%s", exc)



def block_source(source: str, seconds: float, reason: str = "服务端拒绝访问") -> None:
    """服务端明确返回 403/429 等拒绝时立即暂停该源，避免逐镜像重试。

    seconds 由调用方根据 Retry-After 或保守默认值提供；状态与普通熔断一样落盘，
    重启不会绕过暂停。不会触发任何代理/IP轮换或认证绕过行为。
    """
    try:
        duration = float(seconds)
    except (TypeError, ValueError):
        duration = 90.0
    if not math.isfinite(duration):
        duration = 90.0
    duration = max(30.0, duration)
    with _lock:
        st = _get(source)
        now = _now()
        already_open = st.state == "open" and st.open_until > now
        st.state = "open"
        st.open_until = max(st.open_until, now + duration)
        st.probing = False
        st.cap = None
        st.floor_rate = RECOVERY_START_RATE
        st.slow_recovery = True
        st.consecutive_failures = max(st.consecutive_failures, TRIP_THRESHOLD)
        st.last_error = str(reason)[:200]
        if not already_open:
            st.last_trip_at = datetime.now()
            st.trips += 1
        log.warning("%s 收到服务端拒绝响应，暂停请求 %.0f 秒：%s",
                    SOURCE_LABELS.get(source, source), duration, st.last_error)
        _persist_locked()


def on_recover(hook) -> None:
    """注册"熔断恢复"回调（如清空各调用方的失败冷却表，让实时数据立刻续上）。"""
    with _lock:
        if hook not in _recover_hooks:
            _recover_hooks.append(hook)


def remaining(source: str = EAST_HIS) -> float:
    """距下一次可发起探测的剩余秒数（未熔断返回 0）。"""
    with _lock:
        return _remaining_locked(source)


def _remaining_locked(source: str) -> float:
    st = _sources.get(source)
    if st is None or st.state != "open":
        return 0.0
    return max(0.0, st.open_until - _now())


def constrained(source: str = EAST_HIS) -> bool:
    """该数据源是否处于恢复限速状态（批量任务据此让位）。"""
    with _lock:
        st = _sources.get(source)
        return st is not None and (st.cap is not None or st.state != "closed")


def status() -> dict:
    """各数据源熔断/限速状态快照（供运维/数据页展示）。"""
    with _lock:
        now = _now()
        out = {}
        for name, st in _sources.items():
            out[name] = {
                "label": SOURCE_LABELS.get(name, name),
                "state": st.state,
                "cooldown_remaining": round(max(0.0, st.open_until - now), 1),
                "rung": st.rung + 1 if st.trips else 0,
                "rungs": len(COOLDOWN_LADDER),
                "rate_cap": None if st.cap is None else round(st.cap, 2),
                "slow_recovery": st.slow_recovery,
                "consecutive_failures": st.consecutive_failures,
                "trips": st.trips,
                "allowed": st.allowed,
                "refused": st.refused,
                "last_error": st.last_error,
                "last_trip_at": (st.last_trip_at.isoformat(timespec="seconds")
                                 if st.last_trip_at else None),
                "recovered_at": (st.recovered_at.isoformat(timespec="seconds")
                                 if st.recovered_at else None),
            }
        return out


def reset() -> None:
    """清空全部熔断状态与落盘文件（测试用）。"""
    with _lock:
        _sources.clear()
        try:
            os.remove(STATE_FILE)
        except FileNotFoundError:
            pass


_restore()
