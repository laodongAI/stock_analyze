# -*- coding: utf-8 -*-
"""T+0 日内回放变体自动优化器（用户需求：固定策略、不用用户选参数）。

分工边界（避免双引擎）：strategy_lab 管日线/波段策略库的参数网格优化；
本模块只管 **T+0 日内回放**（run_daytrade_backtest 引擎）的 6 个内置变体：
每日收盘自动对评估池逐只回放、落账本、滚动评分、自动选用历史最优变体。

闭环：
  1. 内置 6 个策略变体（固定，不再暴露参数给用户）；
  2. 每个交易日收盘后，自动对「扫描池」（流动性前 N + 持仓）逐只回放当日数据，
     每个变体各跑一遍，结果写入 strategy_ledger（SQLite）；
  3. 汇总滚动评分（近 EVAL_WINDOW 日平均收益），选出当前最优变体写入
     variant_score；回放接口与盯盘展示自动使用最优变体；
  4. 每日复盘报告落 data_cache/logs/selfopt_YYYYMMDD.log，谁在进步谁在退步一目了然。

设计原则：
  - 评估用与实盘回放完全相同的引擎（run_daytrade_backtest），无前视；
  - 每个变体每天每个标的一条账本记录，样本随交易日自动增厚；
  - 评分用平均收益而非单日最好（防过拟合到运气日）；
  - 变体集合是封闭的（不搜索连续参数空间）——避免在小样本上精调出伪最优。
"""
import threading
import time
from datetime import datetime

from . import store
from .backtest import run_daytrade_backtest
from .bonds import bond_stock_mapping, fetch_bond_minute, fetch_index_minute
from .config import BOND_COST
from .data import fetch_stock_kline
from .log import get_logger

log = get_logger("selfopt")

# ---- 内置策略变体（封闭集合，命名即含义） ----
VARIANTS = [
    ("turn_strict",  "MACD拐点·全确认", dict(entry_mode="turn", use_kdj=True, use_vol=True, use_index=True)),
    ("turn_loose",   "MACD拐点·轻确认", dict(entry_mode="turn", use_kdj=False, use_vol=False, use_index=False)),
    ("swing_deep",   "波段摆动·大波段", dict(entry_mode="swing", use_kdj=True, use_vol=False, use_index=True)),
    ("swing_all",    "波段摆动·全指纹", dict(entry_mode="swing", use_kdj=False, use_vol=False, use_index=False)),
    ("turn_noidx",   "MACD拐点·不看盘口", dict(entry_mode="turn", use_kdj=True, use_vol=True, use_index=False)),
    ("swing_kdj",    "波段摆动·KDJ出场", dict(entry_mode="swing", use_kdj=True, use_vol=False, use_index=True)),
]
VARIANT_IDS = [v[0] for v in VARIANTS]

EVAL_POOL = 15           # 每日评估标的数（流动性前 N）
EVAL_WINDOW = 10         # 滚动评分窗口（交易日）
REVIEW_AT = (15, 5)      # 收盘后 15:05 触发每日复盘

_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_ledger(
  day TEXT, code TEXT, variant TEXT,
  trades INTEGER, win_rate REAL, total_ret REAL, buy_hold REAL,
  PRIMARY KEY(day, code, variant));
CREATE TABLE IF NOT EXISTS variant_score(
  variant TEXT PRIMARY KEY, days_evaluated INTEGER, avg_ret REAL,
  win_rate REAL, recent_ret REAL, updated_at TEXT);
"""


def _db():
    conn = store.connect()
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def _pool_codes():
    """评估池：真实持仓优先 + 流动性前 N（与预警扫描池口径一致）。"""
    codes = []
    try:
        from .trading import manager
        codes += [p["code"] for p in manager.list_positions("live") if p["num"] > 0]
    except Exception:
        pass
    try:
        from .bonds import fetch_bond_spot
        spot = fetch_bond_spot()
        for c in spot.sort_values("amount", ascending=False)["code"].astype(str):
            if c not in codes:
                codes.append(c)
            if len(codes) >= EVAL_POOL:
                break
    except Exception as exc:
        log.warning("评估池取快照失败：%s", exc)
    return codes[:EVAL_POOL]


def evaluate_day(day: str | None = None, codes: list | None = None) -> dict:
    """对评估池逐只回放某交易日（默认最近交易日），6 变体各跑一遍并落账本。"""
    codes = codes or _pool_codes()
    if not codes:
        return {"ok": False, "msg": "评估池为空（快照未就绪）"}
    done, failed = 0, 0
    for code in codes:
        try:
            df = fetch_bond_minute(code, "5")
            if df is None or df.empty:
                failed += 1
                continue
            day_ts = df["date"].max() if not day else pd_ts(day)
            df_day = df[df["date"] == day_ts].reset_index(drop=True)
            if len(df_day) < 20:
                failed += 1
                continue

            def same_day(g, day_ts=day_ts):
                # 默认参数绑定本轮 day_ts（B023）：函数定义后立即同轮调用，语义不变
                g = g[g["date"] == day_ts].reset_index(drop=True)
                return g if len(g) >= 20 else None

            idx_df = same_day(fetch_index_minute("000001", "5"))
            try:
                sc = bond_stock_mapping(code).get("stock_code")
                stk_df = same_day(fetch_stock_kline(sc, "5")) if sc else None
            except Exception:
                stk_df = None

            results = {}
            for vid, _name, kwargs in VARIANTS:
                try:
                    r = run_daytrade_backtest(df_day, code, idx_df, stk_df, BOND_COST,
                                              **kwargs)
                    results[vid] = r.metrics
                except Exception as exc:
                    log.debug("变体 %s 回放 %s 失败：%s", vid, code, exc)
            if not results:
                failed += 1
                continue
            day_str = str(day_ts.date())
            with _db() as c:
                for vid, m in results.items():
                    c.execute("""INSERT OR REPLACE INTO strategy_ledger
                        (day,code,variant,trades,win_rate,total_ret,buy_hold)
                        VALUES (?,?,?,?,?,?,?)""",
                              (day_str, code, vid, m["trades"], m["win_rate"],
                               m["total_return"], m["buy_hold"]))
            done += 1
        except Exception as exc:
            failed += 1
            log.warning("评估 %s 失败：%s", code, exc)
    _rescore()
    log.info("每日策略评估完成：%d 成功 / %d 失败 / 池 %d 只", done, failed, len(codes))
    return {"ok": done > 0, "done": done, "failed": failed, "pool": len(codes)}


def pd_ts(day: str):
    import pandas as pd
    return pd.Timestamp(day)


def _rescore():
    """滚动重评分：每个变体近 EVAL_WINDOW 个交易日的平均收益 → variant_score。"""
    try:
        with _db() as c:
            days = [r[0] for r in c.execute(
                "SELECT DISTINCT day FROM strategy_ledger ORDER BY day DESC LIMIT ?",
                (EVAL_WINDOW,)).fetchall()]
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for vid, _name, _kw in VARIANTS:  # 评分只需变体 id，名称不参与计算（B007）
                if not days:
                    continue
                marks = ",".join("?" * len(days))
                # 只统计「有交易」的日-标的样本：零交易变体无验证能力，
                # 不能因「没亏」而躺赢评分（阴跌日全市场亏损时 0 笔变体会假胜出）
                row = c.execute(
                    f"""SELECT COUNT(*), AVG(total_ret), AVG(win_rate)
                        FROM strategy_ledger WHERE variant=? AND day IN ({marks})
                        AND trades > 0""",
                    (vid, *days)).fetchone()
                n_samples, avg_ret, avg_win = row
                c.execute("""INSERT OR REPLACE INTO variant_score
                    (variant, days_evaluated, avg_ret, win_rate, recent_ret, updated_at)
                    VALUES (?,?,?,?,?,?)""",
                          (vid, n_samples, avg_ret, avg_win, avg_ret, now))
            c.commit()
    except Exception:
        log.exception("变体重评分失败")


def best_variant() -> dict:
    """当前最优变体（近 EVAL_WINDOW 日平均收益最高；无评分时默认 turn_strict）。"""
    try:
        with _db() as c:
            row = c.execute("""SELECT variant, days_evaluated, avg_ret, win_rate
                               FROM variant_score WHERE days_evaluated > 0
                               ORDER BY avg_ret DESC LIMIT 1""").fetchone()
        names = {v[0]: v[1] for v in VARIANTS}
        if row:
            name = names.get(row[0], row[0])
            return {"variant": row[0], "name": name, "days": row[1],
                    "avg_ret": row[2], "win_rate": row[3]}
    except Exception:
        pass
    return {"variant": "turn_strict", "name": "MACD拐点·全确认", "days": 0,
            "avg_ret": None, "win_rate": None}


def variant_kwargs(variant_id: str) -> dict:
    """变体 id → 引擎参数。未知 id 回退最优变体。"""
    for vid, _name, kwargs in VARIANTS:
        if vid == variant_id:
            return kwargs
    return dict(VARIANTS[[v[0] for v in VARIANTS].index(best_variant()["variant"])][2])


def daily_report() -> dict:
    """生成当日策略体检报告（谁在进步/退步/谁被选中）。"""
    best = best_variant()
    with _db() as c:
        days = [r[0] for r in c.execute(
            "SELECT DISTINCT day FROM strategy_ledger ORDER BY day DESC LIMIT ?",
            (EVAL_WINDOW,)).fetchall()]
        rows = []
        if days:
            marks = ",".join("?" * len(days))
            for vid, name, _kw in VARIANTS:
                r = c.execute(
                    f"""SELECT AVG(total_ret), AVG(win_rate), SUM(trades)
                        FROM strategy_ledger WHERE variant=? AND day IN ({marks})""",
                    (vid, *days)).fetchone()
                rows.append({"variant": vid, "name": name, "avg_ret": r[0],
                             "win_rate": r[1], "trades": r[2] or 0})
    rows.sort(key=lambda r: -(r["avg_ret"] or -9))
    return {"best": best, "window_days": len(days), "ranking": rows}


_thread = None
_stop_event = threading.Event()
_thread_lock = threading.Lock()


def start_review_thread():
    """每日收盘后自动复盘线程（幂等）：到点评估当日，落账本并重评分。"""
    global _thread
    def _loop():
        while not _stop_event.is_set():
            try:
                now = datetime.now()
                today = now.strftime("%Y-%m-%d")
                # 已收盘（过 15:05）且今天未评估过 → 执行
                if (now.hour, now.minute) >= REVIEW_AT:
                    with _db() as c:
                        done = c.execute(
                            "SELECT COUNT(*) FROM strategy_ledger WHERE day=?",
                            (today,)).fetchone()[0]
                    if done == 0:
                        try:
                            evaluate_day(today)
                        except Exception:
                            log.exception("每日策略评估失败")
                # 每天只尝试到 23:59，之后到次日 15:05 前每小时轮询一次
                if _stop_event.wait(3600 if now.hour >= REVIEW_AT[0] else 600):
                    break
            except Exception:
                log.exception("自我优化线程异常")
                if _stop_event.wait(600):
                    break

    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop_event.clear()
        _thread = threading.Thread(target=_loop, daemon=True, name="selfopt")
        _thread.start()
    log.info("策略自我优化线程已启动（每日 %02d:%02d 收盘复盘，滚动 %d 日评分）",
             *REVIEW_AT, EVAL_WINDOW)
    return True


def stop_review_thread(timeout: float = 10.0) -> bool:
    global _thread
    with _thread_lock:
        _stop_event.set()
        thread = _thread
    if thread is None:
        return True
    thread.join(max(0.0, float(timeout)))
    stopped = not thread.is_alive()
    if stopped:
        _thread = None
    return stopped


def status() -> dict:
    """自我优化状态（供 /api/selfopt/report）。"""
    rep = daily_report()
    return {"ok": True, **rep,
            "pool_size": EVAL_POOL, "eval_window": EVAL_WINDOW}
