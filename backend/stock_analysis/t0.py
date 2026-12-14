# -*- coding: utf-8 -*-
"""T+0 拐点交易策略层（转债 T+0 特性：日内反复买卖，底拐买/顶拐卖）。

设计依据（2026-11-10 本地 33 天 5 分钟数据挖掘，见 docs/T0策略研究.md）：
  - 5 分钟尺度「追涨」整体负期望：顺势拉升后 30 分钟均值 -0.17%、胜率 39% →
    **绝不追涨**，只在底部拐点介入；
  - 逆势拉升（大盘跌而转债拉）均值不差但**尾部肥近一倍**（worst -9.9% vs -5.7%）
    → 即用户经验中的「假反弹随后跳水」：不是必跌，是偶发崩塌 → 一律排除买入
    并在持仓时推离场警示；
  - 卖出不按固定 % 止损（T+0 高频场景过钝），按**大盘/正股拐点**决定离场。

信号定义（全部 1 分钟级别，fail-quiet：数据不全的标的本轮跳过）：
  买点（同时满足）：
    1. 底部拐点：1分钟 build_signals 的 turn_up（MACD柱谷底翻转+KDJ低位金叉+RSI回升）
    2. 放量：1分钟量比（最新量/过去30根均值）≥ T0_VOL_RATIO
    3. 大盘或正股至少一个处于 1分钟 MACD 多头（dif>dea）——排除纯逆势拉升
  卖点（持仓标的，任一满足）：
    1. 1分钟 turn_dn（顶拐）
    2. 大盘与正股 1分钟 MACD 同时空头（dif<dea）
    3. 跌破分时均价线（VWAP）且 1 分钟三连阴
  诱多警示（不买+持仓快走）：大盘5分<0 且 正股5分<0 且 转债5分拉≥0.8%

推送复用 AlertEngine.push（kind 前缀 T+0，前端预警中心直接可见，去重 30 分钟）。
"""
import threading
import time
from datetime import datetime

import numpy as np
import pandas as pd

# 注：is_trading_time 由监控线程函数内局部导入（见 _monitor_loop），模块级无需引 store
from .bonds import fetch_bond_minute, fetch_index_minute
from .config import BOND_MINUTE_PARAMS
from .indicators import macd
from .log import get_logger
from .signals import build_signals

log = get_logger("t0")

# ---- 参数（据研究结论调定；调参前重跑 data_cache/research_t0_fake_rebound.py）----
T0_VOL_RATIO = 2.0        # 1分钟量比阈值（最新量/30根均量）
T0_TOP_RANK = 5           # 放量排名前 N 才推买点
T0_SCAN_INTERVAL = 60     # 交易时段扫描间隔（秒，1分钟级）
T0_POOL_TOP = 12          # 放量扫描池大小（持仓 + 比价表量比前 N）
T0_MACRO_POOL_TOP = 8     # 宏观精选池注入数量（宏观多因子选券 top M）
T0_PUMP_5M = 0.008        # 逆势拉升判定：转债 5 分钟涨幅阈值

# 宏观池缓存 (时间戳, regime, codes)：select_bonds 依赖比价表/条款档案，5 分钟复用
_macro_pool_cache = None
_macro_pool_lock = threading.Lock()

_state = {"last_scan": None, "last_signals": [], "volume_rank": [], "error": None}
_state_lock = threading.Lock()
_thread = None
_stop_event = threading.Event()
_thread_lock = threading.Lock()

# 指标缓存 {code: (ts, dif, dea)}：1 分钟线每只每轮都要，60 秒内复用
_macd_cache = {}
_cache_ttl = 55.0


def _macd1m(secid_kind: str, code: str):
    """1分钟 MACD（带 55s 缓存）。kind: bond/index。"""
    key = f"{secid_kind}_{code}"
    now = time.time()
    hit = _macd_cache.get(key)
    if hit and now - hit[0] < _cache_ttl:
        return hit[1]
    try:
        if secid_kind == "index":
            df = fetch_index_minute(code, "1")
        elif secid_kind == "stock":
            from .data import fetch_stock_kline
            df = fetch_stock_kline(code, "1")
        else:
            df = fetch_bond_minute(code, "1")
        if df is None or len(df) < 40:
            _macd_cache[key] = (now, None)
            return None
        m = macd(df["close"])
        out = pd.concat([df.reset_index(drop=True), m.reset_index(drop=True)], axis=1)
        _macd_cache[key] = (now, out)
        return out
    except Exception as exc:
        log.debug("1分钟MACD %s %s 失败：%s", secid_kind, code, exc)
        _macd_cache[key] = (now, None)
        return None


def _bull_state(m: pd.DataFrame | None) -> bool | None:
    """MACD 多头（dif>dea）；None=数据不足。"""
    if m is None or m.empty:
        return None
    return bool(m["dif"].iloc[-1] > m["dea"].iloc[-1])


def volume_rank(top_n: int = T0_POOL_TOP) -> list:
    """全市场放量排名（按比价表现量比近似：5分钟成交额增量/存量市值不可得，
    用「当日成交额 / 剩余规模」与涨速合成——排名稳定且零额外请求）。
    返回 [{code, name, heat}]，heat=热度分（成交额占比 + 涨速）。"""
    from .bonds import fetch_bond_spot
    try:
        df = fetch_bond_spot()
    except Exception as exc:
        log.warning("放量排名取快照失败：%s", exc)
        return []
    if df.empty:
        return []
    df = df.copy()
    amt_med = df["amount"].median() or 1
    # 热度 = 成交额相对市场中位数的倍数（log 压缩），量能异常放大者优先
    df["heat"] = np.log1p(df["amount"] / amt_med)
    df = df.sort_values("heat", ascending=False).head(top_n)
    return [{"code": str(r["code"]), "name": str(r["name"]),
             "amount": float(r["amount"]), "heat": round(float(r["heat"]), 2)}
            for _, r in df.iterrows()]


def _pool_codes() -> list:
    """扫描池（闭环修正：宏观选债结果注入微观执行）。

    构成 = 真实持仓 ∪ 宏观精选池前 M ∪ 放量热度前 N，且随宏观闸门联动：
      - 闸门正常（risk_on/neutral 等）：三路并集，微观热度主导；
      - 闸门收紧（risk_off/high_risk）：收窄为 持仓 ∪ 宏观精选池——
        高波动/下行期妖债放量多为高危形态（8问研究：天量长上影回调59%），
        只做宏观因子选出的"值得做"的券。
    宏观池带 5 分钟缓存（select_bonds 依赖比价表/条款档案，成本较高）。
    """
    codes = []
    try:
        from .trading import manager
        codes += [p["code"] for p in manager.list_positions("live") if p["num"] > 0]
    except Exception as exc:
        log.debug("T+0 扫描池读持仓失败：%s", exc)

    # 宏观闸门 + 精选池（缓存 5 分钟；失败按闸门正常处理，绝不阻断微观扫描）
    global _macro_pool_cache
    regime, macro_codes = "neutral", []
    now = time.time()
    with _macro_pool_lock:
        cached = _macro_pool_cache
    if cached and now - cached[0] < 300:
        regime, macro_codes = cached[1], cached[2]
    else:
        try:
            from .macro import macro_snapshot, select_bonds
            snap = macro_snapshot()
            # 闸门：趋势 risk_off，或波动处于高位（尾部风险大，见 t0 模块文档第2条）
            regime = str(snap.get("trend") or "neutral")
            if regime != "risk_off" and str(snap.get("vol_zone")) == "高波动":
                regime = "risk_tight"
            picked = select_bonds(top_n=T0_MACRO_POOL_TOP, macro=snap)
            macro_codes = [str(b.get("code")) for b in (picked.get("rows") or [])
                           if b.get("code")]
        except Exception as exc:
            log.debug("T+0 宏观池获取失败（按闸门正常处理）：%s", exc)
        with _macro_pool_lock:
            _macro_pool_cache = (time.time(), regime, list(macro_codes))
    for c in macro_codes:
        if c not in codes:
            codes.append(c)

    if regime in ("risk_off", "risk_tight"):
        return codes[: T0_MACRO_POOL_TOP + 6]   # 收窄：持仓+宏观池，不放量扩展
    for item in volume_rank(T0_POOL_TOP):
        if item["code"] not in codes:
            codes.append(item["code"])
    return codes[: T0_POOL_TOP + T0_MACRO_POOL_TOP + 6]


def _fake_pump_check(code: str, bond_chg5: float, idx_chg5: float,
                     stock_chg5: float | None) -> bool:
    """诱多判定：大盘5分<0 且 正股5分<0 且 转债5分拉升（正股数据缺失时只看大盘+转债）。"""
    if bond_chg5 is None or idx_chg5 is None:
        return False
    if stock_chg5 is None:
        return idx_chg5 < 0 and bond_chg5 >= T0_PUMP_5M
    return idx_chg5 < 0 and stock_chg5 < 0 and bond_chg5 >= T0_PUMP_5M


def _chg_n(m: pd.DataFrame | None, n: int = 5) -> float | None:
    if m is None or len(m) < n + 2:
        return None
    c = m["close"]
    base = c.iloc[-(n + 1)]
    return float(c.iloc[-1] / base - 1) if base else None


def scan_once(alert_fn=None) -> dict:
    """执行一轮 T+0 扫描，返回信号清单（并推送）。"""
    signals = []
    sh1 = _macd1m("index", "000001")
    sh_bull = _bull_state(sh1)
    sh_chg5 = _chg_n(sh1, 5)
    if sh1 is None:
        with _state_lock:
            _state.update(error="大盘1分钟数据不可用，本轮跳过", last_scan=_now_hms())
        return {"ok": False, "msg": "大盘1分钟数据不可用"}

    from .bonds import bond_stock_mapping
    pool = _pool_codes()
    held = _held_codes()
    ratios = {}

    for code in pool:
        try:
            # 一次抓取复用：量比/MACD/信号 共用同一份 1 分钟线（含 OHLCV + dif/dea/hist）
            df = _macd1m("bond", code)
            if df is None or "volume" not in df.columns:
                continue
            vol = df["volume"]
            base = vol.iloc[-31:-1].mean()
            vr = float(vol.iloc[-1] / base) if base and base > 0 else 0.0
            ratios[code] = vr

            # 正股 1 分钟（数据缺失时不阻断该标的的其它判定）
            stock_chg5 = stock_bull = None
            try:
                sc = bond_stock_mapping(code).get("stock_code")
                if sc:
                    sm = _macd1m("stock", sc)
                    stock_bull = _bull_state(sm)
                    stock_chg5 = _chg_n(sm, 5)
            except Exception:
                pass

            bond_chg5 = _chg_n(df, 5)

            # ---- 诱多警示（持仓时尤其实用）----
            if _fake_pump_check(code, bond_chg5, sh_chg5, stock_chg5):
                stk_txt = f"{stock_chg5:+.2%}" if stock_chg5 is not None else "未知"
                signals.append({"code": code, "kind": "T+0诱多警示", "side": "avoid",
                                "detail": f"大盘5分{sh_chg5:+.2%}/正股5分{stk_txt}"
                                          f" 走弱而转债逆势拉升{bond_chg5:+.2%}，"
                                          "疑似诱多（历史尾部 -9.9%），勿追、持仓考虑减仓"})
                continue

            sig = build_signals(df, BOND_MINUTE_PARAMS, index_min_df=sh1)
            turn_up = bool(sig["turn_up"].iloc[-1]) if "turn_up" in sig else False
            turn_dn = bool(sig["turn_dn"].iloc[-1]) if "turn_dn" in sig else False

            # ---- 买入：底拐 + 放量 + 大盘/正股至少一个多头 ----
            confirm = (sh_bull is True) or (stock_bull is True)
            # 开盘 15 分钟观察期（用户 2026-11-20）：买点压制只观察；卖出/诱多警示保留
            from .store import in_opening_window
            if turn_up and vr >= T0_VOL_RATIO and confirm and not in_opening_window():
                signals.append({"code": code, "kind": "T+0买点", "side": "buy",
                                "detail": f"1分钟底拐+量比{vr:.1f}"
                                          f"+大盘{'多' if sh_bull else '-'}/正股{'多' if stock_bull else '-'}配合"})

            # ---- 卖出（仅持仓）：顶拐 / 双空头 / 破 VWAP 三连阴 ----
            if code in held:
                sell_reasons = []
                if turn_dn:
                    sell_reasons.append("1分钟顶拐")
                if sh_bull is False and stock_bull is False:
                    sell_reasons.append("大盘与正股1分钟MACD双空头")
                w = _vwap_vol(df)
                vwap = float((df["close"] * w).sum() / max(float(w.sum()), 1))
                last3 = df["close"].iloc[-3:]
                if df["close"].iloc[-1] < vwap and (last3.diff().dropna() < 0).all():
                    sell_reasons.append("跌破分时均价+三连阴")
                if sell_reasons:
                    signals.append({"code": code, "kind": "T+0卖出信号", "side": "sell",
                                    "detail": "；".join(sell_reasons)
                                              + "（T+0 离场依据大盘/正股拐点，非固定止损）"})
        except Exception as exc:
            log.debug("T+0 扫描 %s 异常：%s", code, exc)

    ranked = sorted(ratios.items(), key=lambda kv: -kv[1])

    # 推送（复用预警引擎去重）
    if alert_fn:
        from .bonds import fetch_bond_spot
        names = {}
        try:
            spot = fetch_bond_spot().set_index("code")
            names = {c: str(spot.loc[c, "name"]) for c in {s["code"] for s in signals}
                     if c in spot.index}
        except Exception:
            pass
        for s in signals:
            alert_fn(s["code"], names.get(s["code"], s["code"]), s["kind"],
                     s["detail"], dedup_extra=s["side"])

    with _state_lock:
        _state.update(last_scan=_now_hms(), last_signals=signals,
                      volume_rank=[{"code": c, "vr": round(v, 2)} for c, v in ranked[:10]],
                      error=None)
    return {"ok": True, "signals": signals}


def _vwap_vol(df: pd.DataFrame) -> pd.Series:
    """分时成交量（防全 0）。"""
    v = df["volume"].fillna(0)
    return v if float(v.sum()) > 0 else pd.Series(np.ones(len(df)), index=df.index)


def _held_codes() -> set:
    try:
        from .trading import manager
        return {p["code"] for p in manager.list_positions("live") if p["num"] > 0}
    except Exception:
        return set()


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def status() -> dict:
    with _state_lock:
        return {**_state, "held": sorted(_held_codes())}


def _loop(alert_fn):
    from .store import is_trading_time
    while not _stop_event.is_set():
        try:
            if is_trading_time():
                scan_once(alert_fn)
                if _stop_event.wait(T0_SCAN_INTERVAL):
                    break
            else:
                # 盘外只做低频心跳（数据沉淀继续，不推信号）
                if _stop_event.wait(180):
                    break
        except Exception as exc:
            log.exception("T+0 监控循环异常：%s", exc)
            with _state_lock:
                _state["error"] = str(exc)
            if _stop_event.wait(60):
                break


def start_monitor(alert_fn):
    """启动 T+0 监控线程（幂等）。"""
    global _thread
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop_event.clear()
        _thread = threading.Thread(target=_loop, args=(alert_fn,), daemon=True, name="t0-monitor")
        _thread.start()
    log.info("T+0 拐点监控已启动（底拐+放量+大盘确认买 / 大盘正股拐点卖 / 诱多排除）")
    return True


def stop_monitor(timeout: float = 10.0) -> bool:
    global _thread
    _stop_event.set()
    thread = _thread
    if thread is None:
        return True
    thread.join(max(0.0, float(timeout)))
    stopped = not thread.is_alive()
    if stopped:
        _thread = None
    return stopped
