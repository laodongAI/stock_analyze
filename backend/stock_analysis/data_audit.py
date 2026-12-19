# -*- coding: utf-8 -*-
"""数据完整性审查与缺口回补（用户 2026-11-20 需求：看清抓了哪些数据、缺什么、一键补）。

审计口径：
  - 分钟 K 类（转债/正股/指数 5 分钟）按"交易日 × 应有券数"对照覆盖矩阵：
    某交易日覆盖数 < 80% × 预期 → 记为缺口日（系统停机/限流造成的洞）；
  - 中间洞 accumulate_minute 的"只补尾部"逻辑覆盖不到，回补走
    指定日期窗口直抓（em_kline beg=end=缺口日）+ merge_minute 落库，
    INSERT OR REPLACE 幂等可重跑；
  - 快照/日频类（比价快照、tick、日线、条款、档案）只报状态不参与回补
    （各有自己的同步线程/日更机制）。

回补任务：进程内单飞（同时只允许一个），逐券限速，失败跳过不中断，
进度经 backfill_status() 供前端轮询。
"""
import threading
import time
from datetime import date as _date, datetime, timedelta

import pandas as pd

from . import store
from .log import get_logger

log = get_logger("data_audit")

# 缺口判定阈值：当日覆盖 < 80% 预期 → 缺口日
GAP_RATIO = 0.8
BACKFILL_INTERVAL = 0.25   # 逐券抓取间隔（秒），防东财限流

# 审计类别（key → 展示名；分钟类带 asset/period 与 universe 口径）
MINUTE_CATEGORIES = [
    {"key": "bond_5min", "name": "转债 5 分钟 K", "asset": "bond", "period": "5",
     "universe": "bond"},
    # 2026-12-14 数据源整合：V2 节点声明 15m/30m，纳入审计与手动回补范围
    # （每日自动沉淀见 market_sync 盘后维护 → bonds.sync_bond_minute_periods）
    {"key": "bond_15min", "name": "转债 15 分钟 K", "asset": "bond", "period": "15",
     "universe": "bond"},
    {"key": "bond_30min", "name": "转债 30 分钟 K", "asset": "bond", "period": "30",
     "universe": "bond"},
    {"key": "stock_5min", "name": "正股 5 分钟 K", "asset": "stock", "period": "5",
     "universe": "stock"},
    {"key": "index_5min", "name": "大盘指数 5 分钟 K", "asset": "index", "period": "5",
     "universe": "index"},
]

_state_lock = threading.Lock()
_backfill_state = {"running": False, "key": None, "done": 0, "total": 0,
                   "ok": 0, "fail": 0, "current": "", "errors": [],
                   "started_at": None, "finished_at": None,
                   "consecutive_fails": 0, "waiting": ""}


def _minute_expected_universe(kind: str) -> int:
    """分钟类每日应有对象数。"""
    if kind == "bond":
        try:
            u = store.load_universe()
            return max(len(u), 1)
        except Exception:
            return 314
    if kind == "stock":
        return len(_stock_codes_expected())
    return 2   # index


def _stock_codes_expected() -> list[str]:
    """Use the same active universe for the audit denominator and backfill."""
    universe = store.load_universe()
    if "stock_code" not in universe:
        return []
    codes = universe["stock_code"].dropna().astype(str).str.strip()
    return sorted(set(codes[codes.str.fullmatch(r"[0-9]{6}")]) - {"000000"})


def audit_all() -> dict:
    """全量审计：分钟覆盖矩阵 + 快照/日频类状态。"""
    conn = store.connect()
    cov = pd.read_sql_query(
        "SELECT asset, period, substr(dt,1,10) AS d, COUNT(DISTINCT code) AS n, "
        "MIN(dt) AS first_dt, MAX(dt) AS last_dt FROM minute_bar "
        "GROUP BY asset, period, d", conn)
    counts = pd.read_sql_query(
        "SELECT asset, period, COUNT(DISTINCT code) AS codes FROM minute_bar "
        "GROUP BY asset, period", conn)
    today = datetime.now().date()

    cats = []
    for c in MINUTE_CATEGORIES:
        sub = cov[(cov["asset"] == c["asset"]) & (cov["period"] == c["period"])]
        expected = _minute_expected_universe(c["universe"])
        if sub.empty or not expected:
            cats.append({**c, "codes": 0, "days": 0, "first": None, "last": None,
                         "completeness": 0.0 if expected else None, "gap_dates": [],
                         "expected_per_day": expected, "backfillable": bool(expected)})
            continue
        days = []
        for _, r in sub.iterrows():
            try:
                d = _date.fromisoformat(r["d"])
            except ValueError:
                continue
            if not store.is_trading_day(d):
                continue
            # 口径：分钟K是按需沉淀（扫描池轮转+访问触发），审计按"全量目标"
            # 对照——覆盖 <80% 预期即缺口日，正是回补要填的洞；源深度不足的
            # 早期缺口会在回补时如实计为失败
            days.append({"date": r["d"], "covered": int(r["n"]),
                         "expected": expected,
                         "ratio": round(int(r["n"]) / expected, 3)})
        full = [x for x in days if x["covered"] >= expected * GAP_RATIO]
        gaps = [x["date"] for x in days if x["covered"] < expected * GAP_RATIO]
        codes = int(counts[(counts["asset"] == c["asset"]) &
                           (counts["period"] == c["period"])]["codes"].iloc[0]) \
            if len(counts[(counts["asset"] == c["asset"]) &
                          (counts["period"] == c["period"])]) else 0
        total_expected = sum(x["expected"] for x in days)
        total_covered = sum(x["covered"] for x in days)
        cats.append({**c, "codes": codes,
                     "days": len(days),
                     "first": str(sub["first_dt"].min())[:10],
                     "last": str(sub["last_dt"].max())[:16],
                     "completeness": round(total_covered / max(total_expected, 1), 3),
                     "covered_days": len(full), "gap_dates": gaps,
                     "gap_detail": [{"date": g, **next(x for x in days if x["date"] == g)}
                                    for g in gaps[:20]],
                     "expected_per_day": expected, "backfillable": True})

    # 快照与日频类（状态展示，不参与回补）
    def _snap_age(name):
        row = conn.execute("SELECT updated_at FROM snapshot WHERE name=?",
                           (name,)).fetchone()
        return row[0] if row else None

    tick_days = conn.execute(
        "SELECT COUNT(DISTINCT substr(ts,1,10)), MAX(ts) FROM market_tick").fetchone()
    daily = conn.execute(
        "SELECT COUNT(DISTINCT code), MAX(date) FROM daily_bar WHERE asset='bond'").fetchone()
    try:
        terms = conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM bond_terms").fetchone()
    except Exception:
        terms = (0, None)
    try:
        profile = conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM bond_profile").fetchone()
    except Exception:
        profile = (0, None)

    cats.append({"key": "comparison", "name": "全市场比价快照",
                 "updated_at": _snap_age("bond_comparison"),
                 "completeness": None, "backfillable": False})
    cats.append({"key": "market_tick", "name": "全市场 10 秒 tick",
                 "days": tick_days[0] or 0, "last": tick_days[1],
                 "completeness": None, "backfillable": False})
    cats.append({"key": "daily_bar", "name": "转债日线", "codes": daily[0],
                 "last": daily[1], "completeness": None, "backfillable": False})
    cats.append({"key": "terms", "name": "转债条款库", "codes": terms[0],
                 "last": terms[1], "completeness": None, "backfillable": False})
    cats.append({"key": "profile", "name": "转债档案库（含退市）", "codes": profile[0],
                 "last": profile[1], "completeness": None, "backfillable": False})
    return {"categories": cats, "audited_at": datetime.now().isoformat(timespec="seconds"),
            "trading_today": store.is_trading_day(today)}


def _backfill_minute(asset: str, period: str, universe_kind: str,
                     gap_dates: list[str]) -> None:
    """逐缺口日逐券回补（后台线程内执行）。"""
    from .data import em_kline, normalize_ohlc
    from .store import merge_minute

    if universe_kind == "bond":
        try:
            codes = store.load_universe()["code"].astype(str).tolist()
        except Exception:
            codes = []
    elif universe_kind == "stock":
        codes = _stock_codes_expected()
    else:
        codes = ["000001", "399006"]

    meta = {"source": "eastmoney_push2his", "unit": "手", "mode": "per_bar",
            "period": str(period)}
    secid_fn = None
    if universe_kind == "bond":
        from .bonds import _bond_secid as secid_fn
    elif universe_kind == "stock":
        from .data import stock_secid as secid_fn
    else:
        from .bonds import _index_secid as secid_fn

    try:
        consecutive_fails = 0
        for gd in gap_dates:
            if not _backfill_state["running"]:
                break   # 用户请求停止/进程退出
            covered = {r[0] for r in store.connect().execute(
                "SELECT DISTINCT code FROM minute_bar WHERE asset=? AND period=? "
                "AND substr(dt,1,10)=?", (asset, period, gd)).fetchall()}
            todo = [c for c in codes if c not in covered]
            for code in todo:
                if not _backfill_state["running"]:
                    break
                with _state_lock:
                    _backfill_state["current"] = f"{gd} {code}"
                    _backfill_state["done"] += 1
                rate_limited = False
                try:
                    df = normalize_ohlc(em_kline(secid_fn(code), str(period), fq="0",
                                                 beg=gd.replace("-", ""),
                                                 end=gd.replace("-", "")), "datetime")
                    if not df.empty:
                        df = df.copy()
                        df["date"] = df["datetime"].dt.normalize()
                        merge_minute(asset, code, period, df, volume_metadata=meta)
                        with _state_lock:
                            _backfill_state["ok"] += 1
                    else:
                        with _state_lock:
                            _backfill_state["fail"] += 1
                            _backfill_state["errors"].append(f"{gd} {code} 空数据")
                except Exception as exc:
                    msg = str(exc)
                    rate_limited = "Disconnected" in msg or "限流" in msg \
                        or "断开了连接" in msg or "拒绝" in msg
                    with _state_lock:
                        _backfill_state["fail"] += 1
                        _backfill_state["errors"].append(f"{gd} {code} {msg[:80]}")
                # 失败退避（2026-11-20 用户报告限流空转）：连续失败成倍放大间隔——
                # 限流期继续 0.3s 节奏只会延长封禁（东财官方提示反复触发 40 分钟+）
                if rate_limited:
                    consecutive_fails += 1
                else:
                    consecutive_fails = 0
                if consecutive_fails >= 20:
                    # 全线被拒（限流生效）：自动暂停——继续硬扛只会延长封禁
                    # （东财官方提示反复触发需 40 分钟+）。用户冷却后重新点「补充数据」。
                    with _state_lock:
                        _backfill_state["running"] = False
                        _backfill_state["finished_at"] = datetime.now().isoformat(
                            timespec="seconds")
                        _backfill_state["errors"].append(
                            "连续 20 次被限流拒绝，任务已自动暂停；请等待 30~40 分钟冷却后重新启动")
                    log.warning("回补任务限流自动暂停：%s", gd)
                    return
                wait = 30 if consecutive_fails >= 15 else                     10 if consecutive_fails >= 8 else                     3 if consecutive_fails >= 3 else BACKFILL_INTERVAL
                with _state_lock:
                    _backfill_state["consecutive_fails"] = consecutive_fails
                    _backfill_state["waiting"] = (
                        f"连续失败 {consecutive_fails} 次，疑似限流，退避 {wait}s 冷却中"
                        if wait > BACKFILL_INTERVAL else "")
                time.sleep(wait)
                with _state_lock:
                    _backfill_state["waiting"] = ""
    finally:
        with _state_lock:
            _backfill_state["running"] = False
            _backfill_state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        log.info("数据回补结束：%s 完成 %d 成功 %d 失败 %d",
                 _backfill_state["key"], _backfill_state["done"],
                 _backfill_state["ok"], _backfill_state["fail"])


def start_backfill(key: str) -> dict:
    """启动缺口回补（单飞：已有任务运行时拒绝）。"""
    cat = next((c for c in MINUTE_CATEGORIES if c["key"] == key), None)
    if cat is None:
        raise ValueError(f"类别 {key} 不支持回补")
    with _state_lock:
        if _backfill_state["running"]:
            raise ValueError("已有回补任务在运行，请稍后")
        _backfill_state.update({"running": True, "key": key, "done": 0, "total": 0,
                                "ok": 0, "fail": 0, "current": "", "errors": [],
                                "started_at": datetime.now().isoformat(timespec="seconds"),
                                "finished_at": None})
    try:
        audit = audit_all()
        me = next(c for c in audit["categories"] if c["key"] == key)
        if not me["expected_per_day"]:
            raise ValueError("缺少有效标的清单，请先同步在市转债及正股")
    except Exception:
        with _state_lock:
            _backfill_state["running"] = False
        raise
    gaps = sorted(me.get("gap_dates") or [], reverse=True)   # 从最近的缺口倒序：
    # 5 分钟源深度只有数月，最早缺口（如 2026-02）大概率抓不到，新缺口优先补
    if not gaps:
        with _state_lock:
            _backfill_state["running"] = False
            _backfill_state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        return {"ok": True, "msg": "没有缺口需要回补", "gaps": 0}
    expected = me["expected_per_day"]
    with _state_lock:
        _backfill_state["total"] = len(gaps) * expected
    threading.Thread(target=_backfill_minute,
                     args=(cat["asset"], cat["period"], cat["universe"], gaps),
                     daemon=True, name="data-backfill").start()
    log.info("数据回补启动：%s 缺口日 %d 个", key, len(gaps))
    return {"ok": True, "msg": f"回补已启动：{len(gaps)} 个缺口日", "gaps": len(gaps)}


def stop_backfill() -> dict:
    """请求停止正在运行的回补（合作式：当前券完成后停止）。"""
    with _state_lock:
        was = _backfill_state["running"]
        _backfill_state["running"] = False
    return {"ok": True, "was_running": was}


def backfill_status() -> dict:
    with _state_lock:
        return dict(_backfill_state)
