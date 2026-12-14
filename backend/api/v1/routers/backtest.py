# -*- coding: utf-8 -*-
"""回测与策略库路由（自 app.py 平移）：4 回测端点 + 策略库 4 端点。"""
import json
import re
import uuid

from dataclasses import replace

import pandas as pd  # RSI 空值判定需要（迁移时曾丢失，导致 /api/backtest 必抛 NameError）
from fastapi import APIRouter, Body, Query

from server.helpers import (code_error, sig_params, BARS_PER_YEAR_MIN,
                       QUAD_PERIODS, _CODE_RE)
from server.responses import err
from stock_analysis import behavior, macro, selfopt, strategy_lab, store
from stock_analysis import strategy_fusion
from stock_analysis import fusion_live, fusion_paper_engine
from stock_analysis.backtest import run_backtest, run_daytrade_backtest
from stock_analysis.strategy_regression import run_intraday_regression
from stock_analysis.bonds import (bond_stock_mapping, fetch_bond_daily,
                                  fetch_bond_kline, fetch_bond_minute,
                                  fetch_index_daily, fetch_index_kline,
                                  fetch_index_minute, resample_minute_from5)
from stock_analysis.config import BOND_COST, BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
from stock_analysis.data import fetch_stock_kline
from stock_analysis.log import get_logger
from stock_analysis.portfolio import run_portfolio
from stock_analysis.signals import build_signals

log = get_logger("api.backtest")

bp = APIRouter()


@bp.post("/api/backtest")
def backtest(body: dict = Body(...)):
    try:
        code = str(body.get("code", "")).strip()
        e = code_error(code)
        if e:
            return err(e)
        period = body.get("period", "15")
        if period not in QUAD_PERIODS:
            return err(f"不支持的周期 {period}")
        base = BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS
        # 前端历史版本曾以百分数 2 表示 2%；引擎统一使用小数 0.02。
        stop_loss = float(body.get("stop_loss", base.stop_loss))
        if 1 <= stop_loss <= 50:
            stop_loss /= 100.0
        take_profit = float(body.get("take_profit", 0))
        if 1 < take_profit <= 100:
            take_profit /= 100.0
        vol_mult = float(body.get("vol_mult", base.vol_mult))
        breakout_window = int(body.get("breakout_window", base.breakout_window))
        if not 0 < stop_loss <= 0.5:
            return err("止损比例需在 0~50% 之间")
        if not 0 <= take_profit <= 1:
            return err("止盈比例需在 0~100% 之间")
        if not 0 < vol_mult <= 10 or not 2 <= breakout_window <= 250:
            return err("成交量倍数或突破窗口参数超出有效范围")
        p = replace(base, stop_loss=stop_loss, take_profit=take_profit,
                    vol_mult=vol_mult, breakout_window=breakout_window)
        market_mode = body.get("market_mode", "any")
        entry_mode = body.get("entry_mode", "breakout")   # breakout=放量突破 / turn=拐点入场
        if market_mode not in ("any", "both", "off") or entry_mode not in ("breakout", "turn"):
            return err("市场过滤或入场模式参数不合法")
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            return err("回测资金需在 1000~1亿元之间")
        if period == "daily":
            df = fetch_bond_daily(code)
            bpy = 252
            sh15 = None
        else:
            df = fetch_bond_kline(code, period)   # 与图表同口径：5分钟沉淀重采样
            bpy = 52 if period == "weekly" else BARS_PER_YEAR_MIN[period]
            sh15 = fetch_index_kline("000001", period)   # 拐点信号的大盘分钟过滤
        if len(df) < 60:
            return err(f"数据不足（{len(df)}根），该接口分钟历史较浅，建议用日线回测")
        sh = fetch_index_daily("000001")
        cyb = fetch_index_daily("399006")
        sig = build_signals(df, p, sh, cyb, market_mode, index_min_df=sh15)
        if entry_mode == "turn":
            sig["entry"] = sig["turn_up"].fillna(False)   # 底部拐点买入；退出沿用止损/趋势破坏/滞涨
        res = run_backtest(sig, code, p, cost=BOND_COST, initial_cash=cash, bars_per_year=bpy)
        step = max(1, len(res.equity) // 500)
        eq = res.equity.iloc[::step]
        tcol = "datetime" if "datetime" in df.columns else "date"
        tdf = res.trades.copy()
        for c in ["entry_time", "exit_time"]:
            if c in tdf.columns:
                tdf[c] = tdf[c].astype(str)
        # ---- K线 + 指标 + 买卖点（与 T+0 回放同款多面板，用户需求）----
        from stock_analysis.indicators import kdj as _kdj, rsi as _rsi, macd as _macd
        _m = _macd(df["close"])
        _k = _kdj(df)
        _r = _rsi(df["close"], (sig_params(period)).rsi_period)
        closes_full = df["close"].reset_index(drop=True)
        ma5 = closes_full.rolling(5, min_periods=1).mean().round(4)
        ma20 = closes_full.rolling(20, min_periods=1).mean().round(4)
        # 买卖点：trades 的 entry/exit 时间在 times 中定位
        # 分钟线时间格式 "MM-DD HH:MM"，日线 "YYYY-MM-DD"——与图表 times 口径一致
        tlist = (df[tcol].dt.strftime("%m-%d %H:%M").tolist() if "datetime" in df.columns
                 else df["date"].dt.strftime("%Y-%m-%d").tolist())
        time_idx = {t: i for i, t in enumerate(tlist)}

        def fmt_entry(value) -> str:
            """把成交时间归一到与 K 线 times 相同的展示格式，避免日期前缀不一致导致买卖点丢失。"""
            ts = pd.to_datetime(value, errors="coerce")
            if pd.isna(ts):
                return str(value)[:16] if len(str(value)) > 16 else str(value)
            return ts.strftime("%m-%d %H:%M") if "datetime" in df.columns else ts.strftime("%Y-%m-%d")
        marks = []
        for t in tdf.to_dict("records"):
            bi = time_idx.get(fmt_entry(str(t["entry_time"])))
            si = time_idx.get(fmt_entry(str(t["exit_time"])))
            if bi is not None:
                marks.append({"i": bi, "kind": "buy", "price": t["entry_price"], "ret": t["ret"]})
            if si is not None:
                marks.append({"i": si, "kind": "sell", "price": t["exit_price"], "ret": t["ret"]})
        _record_backtest_run("single", code, period, res.metrics,
                             strategy=f"entry:{entry_mode}",
                             detail={"range": [str(df[tcol].iloc[0]), str(df[tcol].iloc[-1])], "bars": len(df)})
        return {"metrics": res.metrics,
                "equity": {"times": eq.index.astype(str).tolist(),
                           "values": eq.round(2).tolist()},
                "trades": tdf.round(4).to_dict("records"),
                "data_range": [str(df[tcol].iloc[0]), str(df[tcol].iloc[-1])],
                "bars": len(df),
                "kline": {"times": tlist,
                          "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
                          "volume": df["volume"].tolist()},
                "indicators": {
                    "ma5": ma5.tolist(), "ma20": ma20.tolist(),
                    "dif": _m["dif"].round(4).tolist(), "dea": _m["dea"].round(4).tolist(),
                    "hist": _m["hist"].round(4).tolist(),
                    "kdj_k": _k["k"].round(2).tolist(), "kdj_d": _k["d"].round(2).tolist(),
                    "kdj_j": _k["j"].round(2).tolist(),
                    "rsi": [None if pd.isna(v) else round(float(v), 1) for v in _r.tolist()],
                },
                "trade_marks": marks}
    except ValueError as exc:
        return err(f"回测参数不合法：{exc}")
    except Exception:
        log.exception("单标的回测失败")
        return err("回测执行失败，请检查代码与周期后重试；详情见服务端日志", 500)


@bp.post("/api/backtest_daytrade")
def backtest_daytrade(body: dict = Body(default={})):
    """T+0 日内回放：单日分钟数据，内置固定策略（系统自选最优变体），
    尾盘强制平仓不隔夜，输出收益率/胜率/交易明细/K线+全指标面板数据。"""
    try:
        code = str(body.get("code", "")).strip()
        e = code_error(code)
        if e:
            return err(e)
        period = str(body.get("period", "5"))
        if period not in ("1", "5"):
            return err("日内回放仅支持 1 或 5 分钟周期")
        # 自我优化：系统按近窗口各内置变体的回放账本自动选用最优变体
        force_variant = str(body.get("force_variant", "")).strip()
        chosen = selfopt.best_variant()
        variant_id = force_variant or chosen["variant"]
        var_kwargs = selfopt.variant_kwargs(variant_id)
        cash = float(body.get("cash", 100000))
        if cash < 1000:
            return err("资金需 >= 1000")

        df = fetch_bond_minute(code, period)
        if df.empty:
            return err("无分钟数据，请先在图表页加载该转债", 404)
        day = str(body.get("date", "")).strip() or str(df["date"].max().date())
        day_ts = pd_timestamp(day)
        df_day = df[df["date"] == day_ts].reset_index(drop=True)
        if len(df_day) < 20:
            return err(f"{day} 当日 bar 不足（{len(df_day)} 根），换一天或先沉淀数据")

        def same_day(g):
            g = g[g["date"] == day_ts].reset_index(drop=True)
            return g if len(g) >= 20 else None

        idx_df = same_day(fetch_index_minute("000001", period))
        try:
            sc = bond_stock_mapping(code).get("stock_code")
            stk_df = same_day(fetch_stock_kline(sc, period)) if sc else None
        except Exception:
            stk_df = None

        r = run_daytrade_backtest(df_day, code, idx_df, stk_df, BOND_COST,
                                  initial_cash=cash, **var_kwargs)
        trades = r.trades.copy()
        for c in ["entry_time", "exit_time"]:
            if c in trades:
                trades[c] = trades[c].astype(str)
        step = max(1, len(r.equity) // 400)

        # ---- K 线 + 全指标数据（前端多面板展示，买卖点按时间对齐标记）----
        from stock_analysis.indicators import kdj as _kdj, rsi as _rsi, macd as _macd
        _m = _macd(df_day["close"])
        _k = _kdj(df_day)
        _r = _rsi(df_day["close"], 14)
        _ma = {n: df_day["close"].rolling(n, min_periods=1).mean().round(4)
               for n in (5, 10, 20)}
        kline = [[str(t), round(float(o), 4), round(float(c), 4), round(float(h), 4),
                  round(float(lo), 4), float(v)]
                 for t, o, c, h, lo, v in zip(df_day["datetime"], df_day["open"],
                                              df_day["close"], df_day["high"],
                                              df_day["low"], df_day["volume"], strict=True)]
        indicators = {
            "ma5": [None if pd_isna(v) else round(float(v), 4) for v in _ma[5]],
            "ma10": [None if pd_isna(v) else round(float(v), 4) for v in _ma[10]],
            "ma20": [None if pd_isna(v) else round(float(v), 4) for v in _ma[20]],
            "dif": [round(float(v), 4) for v in _m["dif"]],
            "dea": [round(float(v), 4) for v in _m["dea"]],
            "hist": [round(float(v), 4) for v in _m["hist"]],
            "kdj_k": [round(float(v), 2) for v in _k["k"]],
            "kdj_d": [round(float(v), 2) for v in _k["d"]],
            "kdj_j": [round(float(v), 2) for v in _k["j"]],
            "rsi": [round(float(v), 2) for v in _r],
        }
        return {"ok": True,
                "day": day,
                "period": period,
                "bars": int(len(df_day)),
                "metrics": r.metrics,
                "equity": [[str(t), round(float(v), 2)] for t, v in r.equity.iloc[::step].items()],
                "trades": trades.round(4).to_dict("records"),
                "kline": kline,
                "indicators": indicators,
                "auto_strategy": {"variant": variant_id, "days": chosen["days"],
                                  "avg_ret": chosen["avg_ret"], "win_rate": chosen["win_rate"],
                                  "note": "系统按近窗口各内置变体的回放账本自动选用；"
                                          "每日收盘后自动复盘评估池并重评分（自我完善闭环）"},
                }
    except ValueError as exc:
        return err(f"回放参数不合法：{exc}")
    except Exception:
        log.exception("T+0 日内回放失败 code=%s", body.get("code"))
        return err("日内回放执行失败，详情见服务端日志", 500)


@bp.get("/api/backtest/universe/coverage")
def backtest_universe_coverage(status: str = Query(default="active")):
    """只读检查本地日线覆盖与末端新鲜度，不触发任何外部行情请求。"""
    try:
        return {"ok": True, **store.bond_daily_coverage(status)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("回测标的池日线覆盖检查失败")
        return err("回测标的池日线覆盖检查失败，详情见服务端日志", 500)



@bp.get("/api/backtest/universe/coverage/range")
def backtest_universe_coverage_range(
    start_date: str = Query(...),
    end_date: str = Query(...),
    status: str = Query(default="active"),
    codes: str = Query(default=""),
):
    """检查指定日期区间的逐交易日日线完整性，不触发外部行情请求。"""
    try:
        selected = [item.strip() for item in codes.replace("，", ",").split(",") if item.strip()]
        return {"ok": True, **store.bond_daily_coverage_range(
            start_date, end_date, status, selected or None)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("回测区间日线覆盖检查失败")
        return err("回测区间日线覆盖检查失败，详情见服务端日志", 500)


@bp.post("/api/backtest_portfolio")
def backtest_portfolio(body: dict = Body(...)):
    try:
        raw_codes = body.get("codes", "")
        if isinstance(raw_codes, (list, tuple)):
            codes = [str(c).strip() for c in raw_codes if str(c).strip()]
        else:
            codes = [c.strip() for c in str(raw_codes).replace("，", ",").split(",") if c.strip()]
        codes = list(dict.fromkeys(codes))
        period = body.get("period", "daily")
        if period not in QUAD_PERIODS:
            return err(f"不支持的周期 {period}")
        base = BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS
        stop_loss = float(body.get("stop_loss", base.stop_loss))
        if 1 <= stop_loss <= 50:
            stop_loss /= 100.0
        take_profit = float(body.get("take_profit", 0))
        if 1 < take_profit <= 100:
            take_profit /= 100.0
        vol_mult = float(body.get("vol_mult", base.vol_mult))
        breakout_window = int(body.get("breakout_window", base.breakout_window))
        if not 0 < stop_loss <= 0.5 or not 0 <= take_profit <= 1:
            return err("止损需在 0~50%、止盈需在 0~100% 之间")
        if not 0 < vol_mult <= 10 or not 2 <= breakout_window <= 250:
            return err("成交量倍数或突破窗口参数超出有效范围")
        p = replace(base, stop_loss=stop_loss, take_profit=take_profit,
                    vol_mult=vol_mult, breakout_window=breakout_window)
        market_mode = body.get("market_mode", "any")
        entry_mode = body.get("entry_mode", "breakout")   # breakout=放量突破 / turn=拐点入场
        if market_mode not in ("any", "both", "off") or entry_mode not in ("breakout", "turn"):
            return err("市场过滤或入场模式参数不合法")
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            return err("回测资金需在 1000~1亿元之间")
        start_date = str(body.get("start_date") or "").strip() or None
        end_date = str(body.get("end_date") or "").strip() or None
        from datetime import date as _date
        try:
            start_bound = _date.fromisoformat(start_date) if start_date else None
            end_bound = _date.fromisoformat(end_date) if end_date else None
        except ValueError:
            return err("回测区间日期必须使用 YYYY-MM-DD")
        if start_bound and end_bound and end_bound < start_bound:
            return err("回测结束日期不能早于开始日期")
        universe_membership = None
        pool_id = str(body.get("pool_id") or "").strip()
        if pool_id:
            pool = store.get_backtest_universe_pool(pool_id)
            if pool is None:
                return err("指定的回测标的池不存在")
            if pool["pool_type"] == "dynamic":
                if period != "daily":
                    return err("动态标的池首期仅支持日线回测，周线/分钟线暂不支持")
                if not start_date or not end_date:
                    return err("动态标的池回测必须明确开始和结束日期")
                snapshots = store.list_backtest_universe_pool_snapshots(
                    pool_id, start_date, end_date)
                snapshot_map = {row["snapshot_date"]: set(row["codes"]) for row in snapshots}
                trading_dates = store.list_bond_daily_trading_dates(start_date, end_date)
                missing_dates = [day for day in trading_dates if day not in snapshot_map]
                if not trading_dates:
                    return err("指定区间没有本地可转债日线交易日期")
                if missing_dates:
                    return err(
                        f"动态池缺少 {len(missing_dates)} 个交易日收盘快照（"
                        f"{', '.join(missing_dates[:5])}）；禁止沿用旧成员或当前成员回填历史"
                    )
                universe_membership = snapshot_map
                codes = sorted(set().union(*snapshot_map.values())) if snapshot_map else []
                if len(codes) < 2:
                    return err("该动态池区间内有效成员不足2只")
            else:
                as_of = start_date or store.last_trading_day().isoformat()
                pool_snapshot = store.get_backtest_universe_pool(pool_id, as_of)
                if not pool_snapshot or not pool_snapshot.get("snapshot_available"):
                    return err(f"静态标的池在 {as_of} 之前没有可用成员快照，不能回填当前成员")
                codes = list(pool_snapshot.get("codes") or [])
        max_codes = 1000 if period in ("daily", "weekly") else 20
        if not 2 <= len(codes) <= max_codes:
            limit_text = "2~1000" if max_codes == 1000 else "2~20"
            return err(f"{period} 周期组合回测需选择 {limit_text} 个转债")
        bad = [c for c in codes if not _CODE_RE.match(c)]
        if bad:
            return err(f"代码必须是6位数字：{'、'.join(bad)}")
        dfs, skipped, skipped_details = {}, [], []
        # 全市场日线只进行有界并发加载；分钟线仍限制在20只以内。
        from concurrent.futures import ThreadPoolExecutor
        def _load_bond(code):
            try:
                frame = fetch_bond_kline(code, period)
                if frame is None or len(frame) < 60:
                    return code, None, "有效历史不足60根"
                # 指标需要预热区间；按周期保留足够历史，避免全市场回测把多年全量 Bar 同时装入内存。
                if start_bound or end_bound:
                    date_values = pd.to_datetime(frame["date"]).dt.date
                    if start_bound:
                        from datetime import timedelta as _timedelta
                        warmup_days = 2200 if period == "weekly" else (600 if period == "daily" else 45)
                        lower_bound = start_bound - _timedelta(days=warmup_days)
                        frame = frame.loc[date_values >= lower_bound].copy()
                    if end_bound:
                        frame = frame.loc[pd.to_datetime(frame["date"]).dt.date <= end_bound].copy()
                if len(frame) < 60:
                    return code, None, "所选区间及指标预热历史不足60根"
                return code, frame.reset_index(drop=True), None
            except Exception as exc:
                return code, None, f"{type(exc).__name__}: {str(exc)[:160]}"
        with ThreadPoolExecutor(max_workers=min(8, len(codes)),
                                thread_name_prefix="portfolio-data") as executor:
            loaded = list(executor.map(_load_bond, codes))
        for code, frame, reason in loaded:
            if frame is None:
                skipped.append(code)
                skipped_details.append({"code": code, "reason": reason})
            else:
                dfs[code] = frame
        if len(dfs) < 2:
            return err(f"有效数据不足2只（跳过：{','.join(skipped)}）")
        total_bars = sum(len(frame) for frame in dfs.values())
        max_total_bars = 1_200_000 if period in ("daily", "weekly") else 300_000
        if total_bars > max_total_bars:
            return err(
                f"本次数据规模为 {total_bars:,} 根，超过 {max_total_bars:,} 根安全上限；"
                "请缩小标的池或使用日线周期，避免回测占用过多内存"
            )
        sh = fetch_index_daily("000001")
        cyb = fetch_index_daily("399006")
        bpy = 52 if period == "weekly" else (252 if period == "daily" else BARS_PER_YEAR_MIN[period])
        # 非日线组合回测必须带同周期大盘线，否则 mkt_turn_filter 失效（审计 A4.2）
        idx_min = None
        if period != "daily":
            try:
                idx_min = fetch_index_kline("000001", period)
            except Exception as exc:
                log.warning("组合回测：大盘 %s 线获取失败，拐点过滤将降级：%s", period, exc)
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.20))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1 <= max_positions <= 20:
            return err("最大持仓数需在1~20之间")
        if not 0.01 <= max_position_pct <= 1:
            return err("单券仓位上限需在1%~100%之间")
        if not 0.1 <= max_total_exposure <= 1:
            return err("组合总仓位上限需在10%~100%之间")
        out = run_portfolio(
            dfs, p, market_mode, cash, sh, cyb, bpy,
            index_min_df=idx_min, entry_mode=entry_mode,
            max_positions=max_positions,
            max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure,
            start_date=start_date, end_date=end_date,
            universe_membership=universe_membership,
        )
        for t in out["trades"]:
            for c in ["entry_time", "exit_time"]:
                t[c] = str(t[c])
        out["skipped"] = skipped
        out["skipped_details"] = skipped_details
        out["requested_codes"] = len(codes)
        out["loaded_codes"] = len(dfs)
        if pool_id:
            out["universe_pool_id"] = pool_id
        out["total_bars"] = total_bars
        return out
    except ValueError as exc:
        return err(f"回测参数不合法：{exc}")
    except Exception:
        log.exception("组合回测失败")
        return err("组合回测执行失败，请检查代码与周期后重试；详情见服务端日志", 500)


# ---------------- 策略库：验证 + 自动调参 ----------------

def _parse_codes(raw, max_n: int = 10) -> tuple[list[str], str | None]:
    """从请求体解析转债代码列表（支持数组或逗号串，中英文逗号均可）。"""
    if isinstance(raw, (list, tuple)):
        codes = [str(c).strip() for c in raw if str(c).strip()]
    else:
        codes = [c.strip() for c in str(raw).replace("，", ",").split(",") if c.strip()]
    if not codes:
        return [], "请至少提供 1 个转债代码"
    if len(codes) > max_n:
        return [], f"一次最多 {max_n} 只转债（当前 {len(codes)} 只）"
    bad = [c for c in codes if not re.match(r"^\d{6}$", c)]
    if bad:
        return [], f"代码必须是6位数字：{'、'.join(bad)}"
    return codes, None


def _load_strategy_dfs(spec, codes: list[str]) -> tuple[dict, list]:
    """按策略周期加载回测数据，返回 ({代码: K线}, 跳过列表)。"""
    dfs, skipped = {}, []
    for code in codes:
        try:
            if spec.timeframe == "daily":
                df = fetch_bond_daily(code)
            else:
                df = fetch_bond_kline(code, spec.timeframe)
        except Exception as exc:
            log.warning("策略 %s：%s 数据获取失败，已跳过：%s", spec.key, code, exc)
            skipped.append(code)
            continue
        if df is None or len(df) < 40:
            skipped.append(code)
            continue
        dfs[code] = df
    return dfs, skipped


def _strategy_ctx_map(spec, codes: list[str], need_stock: bool) -> dict:
    """构建策略所需的关联行情（大盘+正股+宏观，失败降级为 None）。"""
    index_min = None
    if spec.timeframe != "daily":
        try:
            index_min = fetch_index_kline("000001", spec.timeframe)
        except Exception as exc:
            log.warning("策略 %s：大盘 %s 线获取失败，关联确认降级：%s",
                        spec.key, spec.timeframe, exc)
    macro_df = None
    if getattr(spec, "needs_macro", False):
        try:
            macro_df = macro.macro_history()
            if macro_df is None or macro_df.empty:
                macro_df = None
        except Exception as exc:
            log.warning("策略 %s：宏观状态计算失败，降级为不过滤：%s", spec.key, exc)
    ctx = {}
    for code in codes:
        stock_min = None
        if need_stock:
            try:
                sc = bond_stock_mapping(code).get("stock_code")
                stock_min = fetch_stock_kline(sc, spec.timeframe) if sc else None
            except Exception as exc:
                log.debug("策略 %s：%s 正股分钟线获取失败：%s", spec.key, code, exc)
        ctx[code] = {"index_min": index_min, "stock_min": stock_min, "macro": macro_df}
    return ctx


@bp.get("/api/strategies")
def strategies():
    """策略库注册表：名称/证据/规则/参数候选值（前端策略库页面渲染用）。"""
    return {"strategies": strategy_lab.registry_payload()}


@bp.post("/api/strategy/run")
def strategy_run(body: dict = Body(default={})):
    """用当前参数验证某条策略（多标的，输出逐标的与组合绩效）。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    key = ""
    codes = []
    try:
        key = str(body.get("strategy", "")).strip()
        if key not in strategy_lab.STRATEGIES:
            return err(f"未知策略：{key or '（空）'}")
        spec = strategy_lab.STRATEGIES[key]
        codes, e = _parse_codes(body.get("codes", ""))
        if e:
            return err(e)
        try:
            cash = float(body.get("cash", 100000))
        except (TypeError, ValueError):
            return err("回测资金必须是有效数字")
        import math
        if not math.isfinite(cash) or not 1000 <= cash <= 100_000_000:
            return err("回测资金需在 1000~1亿元之间")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return err("策略参数 params 必须是对象")
        dfs, skipped = _load_strategy_dfs(spec, codes)
        if not dfs:
            return err(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        ctx_map = _strategy_ctx_map(
            spec, list(dfs),
            need_stock=(key in ("t0_turn", "daily_vol_breakout")),
        )
        out = strategy_lab.run_spec_multi(
            key, dfs, params=params, ctx_map=ctx_map, cash=cash,
        )
        out["skipped"] = skipped
        return out
    except (TypeError, ValueError) as exc:
        return err(f"参数不合法：{exc}")
    except Exception:
        log.exception("策略验证失败 strategy=%s codes=%s", key, ",".join(codes))
        return err("策略验证失败，请查看服务端日志中的 strategy/codes 与完整异常堆栈", 500)


@bp.post("/api/strategy/fusion/run")
def strategy_fusion_run(body: dict = Body(default={})):
    """按多维规律配置执行可转债5分钟历史回测。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    code = str(body.get("code", "")).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        config = body.get("config")
        if not isinstance(config, dict):
            return err("config必须是融合策略配置对象")
        cash = float(body.get("cash", 100000))
        stop_loss = body.get("stop_loss")
        take_profit = body.get("take_profit")
        max_hold_bars = int(body.get("max_hold_bars", 12))
        intraday_only = body.get("intraday_only", True)
        if not isinstance(intraday_only, bool):
            return err("intraday_only必须是布尔值")
        df = fetch_bond_kline(code, "5")
        if df is None or len(df) < 30:
            return err("该转债5分钟历史数据不足30根，暂不能执行融合回测")
        stock_df = None
        try:
            stock_code = bond_stock_mapping(code).get("stock_code")
            if stock_code:
                stock_df = fetch_stock_kline(stock_code, "5")
        except Exception:
            log.exception("融合回测读取正股分钟行情失败 code=%s", code)
        return strategy_fusion.run_fusion_backtest(
            df, code, config, cash=cash, stop_loss=stop_loss,
            take_profit=take_profit, max_hold_bars=max_hold_bars,
            intraday_only=intraday_only, stock_bars=stock_df,
        )
    except (TypeError, ValueError) as exc:
        return err(f"融合策略参数不合法：{exc}")
    except Exception:
        log.exception("多规律融合策略回测失败 code=%s", code)
        return err("融合策略回测失败，请查看服务端日志中的 code 与完整异常堆栈", 500)



@bp.post("/api/strategy/oversold-rebound/run")
def strategy_oversold_rebound_run(body: dict = Body(default={})):
    """可转债15分钟超跌止跌反弹策略回测。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    code = str(body.get("code", "")).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        from stock_analysis import oversold_rebound
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            return err("回测资金需在1000~1亿元之间")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return err("params必须是对象")
        bars = fetch_bond_kline(code, "15")
        if bars is None or len(bars) < 100:
            return err("该转债15分钟历史行情不足100根，无法完成超跌窗口预热")
        index_daily = fetch_index_daily("000001")
        if index_daily is None or index_daily.empty:
            return err("指数日线不可用，市场环境过滤失败关闭，本次不执行回测")
        return oversold_rebound.run_oversold_rebound_backtest(
            bars, index_daily, code, cash=cash, params=params)
    except (TypeError, ValueError) as exc:
        return err(f"超跌反弹策略参数不合法：{exc}")
    except Exception:
        log.exception("超跌反弹策略回测失败 code=%s", code)
        return err("超跌反弹策略回测失败，请查看服务端日志", 500)




@bp.post("/api/strategy/oversold-rebound/portfolio")
def strategy_oversold_rebound_portfolio(body: dict = Body(default={})):
    """多只可转债共享现金的超跌反弹组合回测。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        raw_codes = body.get("codes", [])
        if isinstance(raw_codes, str):
            codes = [x.strip() for x in raw_codes.replace("，", ",").split(",") if x.strip()]
        elif isinstance(raw_codes, (list, tuple)):
            codes = [str(x).strip() for x in raw_codes if str(x).strip()]
        else:
            return err("codes必须是数组或逗号分隔字符串")
        codes = list(dict.fromkeys(codes))
        if not 2 <= len(codes) <= 10:
            return err("组合回测需选择2~10只可转债")
        for code in codes:
            e = code_error(code)
            if e:
                return err(e)
        from stock_analysis import oversold_rebound
        cash = float(body.get("cash", 100000))
        params = body.get("params") or {}
        if not isinstance(params, dict) or not 1000 <= cash <= 100_000_000:
            return err("资金或策略参数不合法")
        index_daily = fetch_index_daily("000001")
        if index_daily is None or index_daily.empty:
            return err("指数日线不可用，市场环境过滤失败关闭，本次不执行组合回测")
        dfs, skipped = {}, []
        for code in codes:
            bars = fetch_bond_kline(code, "15")
            if bars is None or len(bars) < 100:
                skipped.append(f"{code}:15分钟行情不足100根")
                continue
            dfs[code] = bars
        if len(dfs) < 2:
            return err(f"有效转债不足2只，无法执行共享资金组合回测（跳过：{';'.join(skipped)}）")
        result = oversold_rebound.run_oversold_rebound_portfolio(
            dfs, index_daily, cash=cash, params=params,
            max_positions=int(body.get("max_positions", 5)),
            max_total_exposure=float(body.get("max_total_exposure", 0.80)))
        result["requested_codes"] = codes
        result["skipped"] = skipped
        return result
    except (TypeError, ValueError) as exc:
        return err(f"超跌反弹组合回测参数不合法：{exc}")
    except Exception:
        log.exception("超跌反弹组合回测失败")
        return err("超跌反弹组合回测失败，请查看服务端日志", 500)


@bp.post("/api/strategy/oversold-rebound/cost-stress")
def strategy_oversold_rebound_cost_stress(body: dict = Body(default={})):
    """超跌反弹策略成本压力测试。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    code = str(body.get("code", "")).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        from stock_analysis import oversold_rebound
        cash = float(body.get("cash", 100000))
        params = body.get("params") or {}
        if not isinstance(params, dict) or not 1000 <= cash <= 100_000_000:
            return err("资金或策略参数不合法")
        bars = fetch_bond_kline(code, "15")
        index_daily = fetch_index_daily("000001")
        if bars is None or len(bars) < 100 or index_daily is None or index_daily.empty:
            return err("15分钟行情或指数日线不足，无法执行成本压力测试")
        return oversold_rebound.run_oversold_rebound_cost_stress(
            bars, index_daily, code, cash=cash, params=params)
    except (TypeError, ValueError) as exc:
        return err(f"成本压力测试参数不合法：{exc}")
    except Exception:
        log.exception("超跌反弹成本压力测试失败 code=%s", code)
        return err("成本压力测试失败，请查看服务端日志", 500)


@bp.post("/api/strategy/oversold-rebound/walk-forward")
def strategy_oversold_rebound_walk_forward(body: dict = Body(default={})):
    """超跌反弹策略冻结规则滚动样本外验证。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    code = str(body.get("code", "")).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        from stock_analysis import oversold_rebound
        cash = float(body.get("cash", 100000))
        params = body.get("params") or {}
        if not isinstance(params, dict) or not 1000 <= cash <= 100_000_000:
            return err("资金或策略参数不合法")
        bars = fetch_bond_kline(code, "15")
        index_daily = fetch_index_daily("000001")
        if bars is None or len(bars) < 200 or index_daily is None or index_daily.empty:
            return err("15分钟行情不足200根或指数日线不可用，无法执行样本外验证")
        return oversold_rebound.run_oversold_rebound_walk_forward(
            bars, index_daily, code, cash=cash, params=params,
            n_splits=int(body.get("n_splits", 3)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)))
    except (TypeError, ValueError) as exc:
        return err(f"样本外验证参数不合法：{exc}")
    except Exception:
        log.exception("超跌反弹样本外验证失败 code=%s", code)
        return err("样本外验证失败，请查看服务端日志", 500)


@bp.get("/api/strategy/oversold-rebound/defaults")
def strategy_oversold_rebound_defaults():
    from stock_analysis.oversold_rebound import DEFAULTS
    return {"strategy": "oversold_rebound_v1", "defaults": DEFAULTS,
            "risk_note": "账户风险预算是计划值；跳空、临停和流动性可能导致实际损失超过预算。"}


@bp.get("/api/strategy/catalog")
def strategy_catalog(category: str | None = Query(default=None)):
    """统一策略目录；聚合现有定义但不隐式初始化策略或授予交易权限。"""
    from stock_analysis import strategy_catalog as catalog
    try:
        return catalog.list_strategy_catalog(category)
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/strategy/definitions/{strategy_id}/versions")
def strategy_definition_versions(strategy_id: str, limit: int = Query(default=100, ge=1, le=500)):
    """列出新领域模型中的策略不可变版本；不混入旧 fusion/StrategySpec 数据。"""
    from stock_analysis import strategy_repository
    try:
        return {"strategy_id": strategy_id,
                "versions": strategy_repository.list_versions(strategy_id, limit)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/strategy/definitions/{strategy_id}")
def strategy_definition(strategy_id: str, version: int | None = Query(default=None, ge=1)):
    """读取新领域模型策略的指定版本；不传version读取最新版本。"""
    from stock_analysis import strategy_repository
    try:
        result = strategy_repository.get_version(strategy_id, version)
    except ValueError as exc:
        return err(str(exc))
    return result if result else err("未找到策略定义版本")


@bp.get("/api/strategy/definitions/{strategy_id}/versions/{version}/events")
def strategy_definition_lifecycle_events(strategy_id: str, version: int):
    """读取策略版本生命周期审计事件。"""
    from stock_analysis import strategy_repository
    try:
        return {"strategy_id": strategy_id, "version": version,
                "events": strategy_repository.list_lifecycle_events(strategy_id, version)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/strategy/definitions/{strategy_id}/versions/{version}/audit")
def strategy_definition_lifecycle_audit(strategy_id: str, version: int):
    """检查生命周期当前状态投影与不可变事件链的一致性。"""
    from stock_analysis import strategy_repository
    try:
        return strategy_repository.audit_lifecycle_projection(strategy_id, version)
    except KeyError as exc:
        return err(str(exc))
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/strategy/definitions/{strategy_id}/versions/{version}/evidence")
def strategy_definition_evidence(strategy_id: str, version: int):
    """读取该策略版本实际登记的审批证据及其内容摘要。"""
    from stock_analysis import strategy_repository
    try:
        return {"strategy_id": strategy_id, "version": version,
                "evidence": strategy_repository.list_validation_evidence(strategy_id, version)}
    except ValueError as exc:
        return err(str(exc))


@bp.post("/api/strategy/definitions/{strategy_id}/versions/{version}/paper-runs")
def create_strategy_paper_run(strategy_id: str, version: int, body: dict = Body(...)):
    """为固定版本组合创建独立模拟账户和待配置运行实例；不启动自动交易。"""
    from stock_analysis import strategy_repository
    try:
        return strategy_repository.create_paper_run_instance(
            strategy_id, version, body.get("initial_cash", 100000),
            created_by=str(body.get("created_by") or "operator"),
        )
    except (TypeError, ValueError) as exc:
        return err(str(exc))


@bp.get("/api/strategy/definitions/{strategy_id}/paper-runs")
def list_strategy_paper_runs(strategy_id: str):
    """读取该组合的模拟运行实例与独立账户摘要。"""
    from stock_analysis import strategy_repository
    try:
        return {"strategy_id": strategy_id,
                "instances": strategy_repository.list_paper_run_instances(strategy_id)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/strategy/combination-center/overview")
def strategy_combination_center_overview():
    from stock_analysis import strategy_repository
    try:
        items = strategy_repository.list_latest_definitions(limit=1000)
        combinations = [item for item in items if item.get("kind") == "combination"]
        assets = [item for item in items if item.get("kind") in {"selection", "buy", "sell", "risk"}]
        runs = strategy_repository.list_paper_run_instances()
        return {"combinations": combinations, "assets": assets, "paper_runs": runs,
                "contract_version": 2, "writable": True}
    except Exception:
        log.exception("读取策略组合中心总览失败")
        return err("读取策略组合中心失败", 500)


@bp.post("/api/strategy/assets/import-legacy")
def import_legacy_strategy_assets():
    """把六套旧策略集拆分为四类可独立版本化资产；只导入，不启用模拟或审批。"""
    try:
        from stock_analysis.strategy_migration import migrate_strategy_set_presets
        return {"ok": True, **migrate_strategy_set_presets()}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("迁移旧策略集资产失败")
        return err("迁移旧策略资产失败", 500)


@bp.get("/api/strategy/assets")
def strategy_domain_assets(kind: str | None = Query(default=None)):
    from stock_analysis import strategy_repository
    allowed = {"selection", "buy", "sell", "risk"}
    if kind and kind not in allowed:
        return err("策略类型仅支持selection/buy/sell/risk")
    try:
        items = strategy_repository.list_latest_definitions(limit=1000)
        result = [item for item in items if item.get("kind") in allowed and (not kind or item.get("kind") == kind)]
        return {"items": result, "total": len(result), "contract_version": 2}
    except Exception:
        log.exception("读取四类策略资产失败")
        return err("读取策略资产失败", 500)


@bp.post("/api/strategy/assets")
def create_strategy_domain_asset(body: dict = Body(...)):
    from stock_analysis import strategy_repository
    from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        kind = StrategyKind(str(body.get("kind") or ""))
        if kind not in {StrategyKind.SELECTION, StrategyKind.BUY, StrategyKind.SELL, StrategyKind.RISK}:
            return err("新策略资产类型仅支持selection/buy/sell/risk")
        strategy_id = str(body.get("strategy_id") or "").strip()
        name = str(body.get("name") or "").strip()
        definition = body.get("definition") or {}
        parameters = body.get("parameters") or {}
        if not isinstance(definition, dict) or not isinstance(parameters, dict):
            return err("definition和parameters必须是对象")
        if not name or len(name) > 80:
            return err("策略名称不能为空且不能超过80个字符")
        latest = strategy_repository.get_version(strategy_id)
        if latest:
            if latest.get("kind") != kind.value:
                return err("同一策略ID不能改变策略类型")
            version = int(latest["version"]) + 1
            parent_version = int(latest["version"])
        else:
            version, parent_version = 1, None
        snapshot = StrategyVersion(
            strategy_id=strategy_id, version=version, kind=kind,
            lifecycle=StrategyLifecycle.DRAFT, definition=definition,
            parameters=parameters, parent_version=parent_version,
        )
        saved = strategy_repository.create_version(
            snapshot, name, str(body.get("description") or ""),
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "创建策略资产"),
        )
        return {"ok": True, **saved}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("创建策略资产失败")
        return err("创建策略资产失败", 500)


@bp.post("/api/strategy/assets/{strategy_id}/versions/{version}/lifecycle")
def transition_strategy_asset_lifecycle(strategy_id: str, version: int, body: dict = Body(...)):
    from stock_analysis import strategy_repository
    from stock_analysis.strategy_domain import StrategyLifecycle
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        current = strategy_repository.get_version(strategy_id, version)
        if not current or current.get("kind") not in {"selection", "buy", "sell", "risk"}:
            return err("四类策略资产版本不存在")
        target = StrategyLifecycle(str(body.get("target") or ""))
        result = strategy_repository.transition_lifecycle(
            strategy_id, version, target, actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or ""), evidence=body.get("evidence") or {},
        )
        return {"ok": True, **result}
    except (KeyError, TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略资产生命周期变更失败")
        return err("策略资产生命周期变更失败", 500)


@bp.post("/api/strategy/combinations")
def create_strategy_combination(body: dict = Body(...)):
    from stock_analysis import strategy_repository
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        saved = strategy_repository.create_four_part_combination_version(
            combination_id=str(body.get("strategy_id") or ""),
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            version=1, refs=body.get("refs") or {},
            account=body.get("account") or {}, execution=body.get("execution") or {},
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "创建策略组合"),
        )
        return {"ok": True, **saved}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("创建策略组合失败")
        return err("创建策略组合失败", 500)


@bp.post("/api/strategy/combinations/{combination_id}/versions")
def create_strategy_combination_version(combination_id: str, body: dict = Body(...)):
    from stock_analysis import strategy_repository
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        latest = strategy_repository.get_version(combination_id)
        if not latest or latest.get("kind") != "combination":
            return err("组合不存在")
        parent_version = int(body.get("parent_version") or 0)
        if parent_version != int(latest["version"]):
            return err("创建新版本必须基于当前最新版本；如需回滚，请复制历史配置生成新版本")
        saved = strategy_repository.create_four_part_combination_version(
            combination_id=combination_id, name=str(body.get("name") or latest.get("snapshot", {}).get("definition", {}).get("name") or "策略组合"),
            description=str(body.get("description") or ""),
            version=int(latest["version"]) + 1, refs=body.get("refs") or {},
            account=body.get("account") or {}, execution=body.get("execution") or {},
            parent_version=parent_version, actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "更新组合配置"),
        )
        return {"ok": True, **saved}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("创建策略组合新版本失败")
        return err("创建策略组合新版本失败", 500)


@bp.post("/api/strategy/combinations/{combination_id}/versions/{version}/lifecycle")
def transition_strategy_combination_lifecycle(combination_id: str, version: int, body: dict = Body(...)):
    from stock_analysis import strategy_repository
    from stock_analysis.strategy_domain import StrategyLifecycle
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        target = StrategyLifecycle(str(body.get("target") or ""))
        result = strategy_repository.transition_lifecycle(
            combination_id, version, target,
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or ""),
            evidence=body.get("evidence") or {},
        )
        return {"ok": True, **result}
    except (KeyError, TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略组合生命周期变更失败")
        return err("策略组合生命周期变更失败", 500)


@bp.post("/api/strategy/combinations/{combination_id}/versions/{version}/risk-review")
def run_strategy_combination_risk_review(combination_id: str, version: int, body: dict = Body(default={})):
    """生成服务端风控预审报告；只有通过的报告才会登记为审批证据。"""
    try:
        from stock_analysis.strategy_validation import run_risk_review
        return {"ok": True, **run_risk_review(
            combination_id, version, actor=str((body or {}).get("actor") or "operator"))}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("策略组合风控预审失败")
        return err("策略组合风控预审失败", 500)


@bp.get("/api/strategy/combinations/{combination_id}/selection-pool")
def get_combination_selection_pool(combination_id: str, version: int | None = Query(default=None)):
    try:
        from stock_analysis.strategy_selection import get_combination_selection_pool as get_pool
        return {"ok": True, **get_pool(combination_id, version)}
    except Exception:
        log.exception("读取组合独立选债池失败")
        return err("读取组合独立选债池失败", 500)


@bp.post("/api/strategy/combinations/{combination_id}/selection-pool/run")
def run_combination_selection_pool(combination_id: str, body: dict = Body(...)):
    try:
        from stock_analysis.strategy_selection import run_combination_selection
        version = int((body or {}).get("version") or 0)
        if version < 1:
            return err("必须指定组合版本")
        result = run_combination_selection(combination_id, version)
        return {"ok": True, **result}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("运行组合独立选债失败")
        return err("运行组合独立选债失败", 500)


@bp.get("/api/strategy/combinations/{combination_id}/selection-pool/runs/{run_id}/review")
def review_combination_selection_pool(combination_id: str, run_id: str):
    try:
        from stock_analysis.strategy_selection import review_combination_selection_run
        return {"ok": True, **review_combination_selection_run(combination_id, run_id)}
    except ValueError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("组合选债快照复盘失败")
        return err("组合选债快照复盘失败", 500)


@bp.get("/api/strategy/combinations/{combination_id}/versions/{version}/audit")
def audit_strategy_combination_lifecycle(combination_id: str, version: int):
    from stock_analysis import strategy_repository
    try:
        return strategy_repository.audit_lifecycle_projection(combination_id, version)
    except (KeyError, ValueError) as exc:
        return err(str(exc))


@bp.get("/api/strategy/fusion/definitions")
def strategy_fusion_definitions():
    """列出每个融合策略的最新版本。"""
    return {"strategies": store.list_fusion_strategies()}


@bp.post("/api/strategy/fusion/research-presets/ensure")
def strategy_fusion_research_presets_ensure():
    """幂等初始化内置研究策略；不授予任何模拟交易审批。"""
    try:
        from stock_analysis import paper_strategy_presets
        return paper_strategy_presets.ensure_research_presets()
    except (TypeError, ValueError) as exc:
        return err(f"内置研究策略配置校验失败：{exc}")
    except Exception:
        log.exception("初始化内置研究策略失败")
        return err("初始化内置研究策略失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/definitions/versions")
def strategy_fusion_definition_versions(limit: int = Query(default=500, ge=1, le=2000)):
    """列出所有不可变策略版本，历史回归必须显式绑定strategy_id+version。"""
    return {"strategies": store.list_fusion_strategy_versions(limit)}


@bp.get("/api/strategy/fusion/definitions/{strategy_id}")
def strategy_fusion_definition(strategy_id: str, version: int | None = Query(default=None)):
    """读取指定融合策略版本；不传version时读取最新版本。"""
    result = store.get_fusion_strategy(strategy_id, version)
    return result if result else err("未找到融合策略定义")


@bp.post("/api/strategy/fusion/save")
def strategy_fusion_save(body: dict = Body(default={})):
    """保存新的融合策略版本；已有strategy_id时追加不可变版本。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        name = str(body.get("name", "")).strip()
        if not name or len(name) > 80:
            return err("策略名称不能为空且不能超过80个字符")
        description = str(body.get("description", "")).strip()[:500]
        config = strategy_fusion.validate_fusion_config(body.get("config"))
        execution = body.get("execution") or {}
        if not isinstance(execution, dict):
            return err("execution必须是对象")
        cash = float(execution.get("cash", 100000))
        stop_loss = float(execution.get("stop_loss", BOND_MINUTE_PARAMS.stop_loss))
        take_profit = float(execution.get("take_profit", BOND_MINUTE_PARAMS.take_profit))
        max_hold_bars = int(execution.get("max_hold_bars", 12))
        intraday_only = execution.get("intraday_only", True)
        if not 1000 <= cash <= 100_000_000:
            return err("回测资金需在1000~1亿元之间")
        if not 0 < stop_loss <= 0.5 or not 0 <= take_profit <= 1:
            return err("止损需在0~50%之间，止盈需在0~100%之间")
        if not 1 <= max_hold_bars <= 240 or not isinstance(intraday_only, bool):
            return err("最长持有bar数或日内持有参数不合法")
        normalized_execution = {
            "cash": cash, "stop_loss": stop_loss, "take_profit": take_profit,
            "max_hold_bars": max_hold_bars, "intraday_only": intraday_only,
            "cost_model": "BOND_COST",
            "fill_rule": "signal_after_bar_close_next_executable_open",
        }
        strategy_id = str(body.get("strategy_id") or uuid.uuid4().hex)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", strategy_id):
            return err("strategy_id格式不合法")
        saved = store.save_fusion_strategy(
            strategy_id, name, description, config, normalized_execution)
        return {**saved, "ok": True}
    except (TypeError, ValueError) as exc:
        return err(f"融合策略定义不合法：{exc}")
    except Exception:
        log.exception("保存融合策略定义失败")
        return err("保存融合策略失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/portfolio/run")
def strategy_fusion_portfolio_run(body: dict = Body(default={})):
    """多转债融合策略组合回测：共享现金池、仓位上限和确定性信号排序。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("融合组合回测至少选择2只可转债")
        execution = definition["execution"]
        cash = float(body.get("cash", execution["cash"]))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1000 <= cash <= 100_000_000:
            return err("组合资金需在1000~1亿元之间")
        p = replace(
            BOND_MINUTE_PARAMS, stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
        )
        dfs, overrides, skipped, stock_linkage, data_ranges = {}, {}, [], {}, {}
        for code in codes:
            df = fetch_bond_kline(code, "5")
            if df is None or len(df) < 60:
                skipped.append(f"{code}:5分钟数据不足60根")
                continue
            stock_df = None
            try:
                stock_code = bond_stock_mapping(code).get("stock_code")
                if stock_code:
                    stock_df = fetch_stock_kline(stock_code, "5")
            except Exception:
                log.exception("组合融合回测读取正股行情失败 code=%s", code)
            signals = strategy_fusion.build_fusion_signals(
                df, definition["config"], stock_bars=stock_df)
            prepared = signals["bars"].reset_index(drop=True)
            prepared["date"] = pd.to_datetime(prepared["datetime"]).dt.normalize()
            dfs[code] = prepared
            data_ranges[code] = [str(prepared["datetime"].iloc[0]), str(prepared["datetime"].iloc[-1])]
            stock_linkage[code] = {
                "available": signals["stock_linkage_available"],
                "match_ratio": signals["stock_linkage_match_ratio"],
                "data_coverage": signals["stock_linkage_data_coverage"],
                "missing_bars": signals["stock_linkage_missing_bars"],
            }
            overrides[code] = {
                "entry": signals["entry"].reset_index(drop=True).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
        if len(dfs) < 2:
            return err(f"有效转债不足2只，无法执行组合回测（跳过：{';'.join(skipped)}）")
        result = run_portfolio(
            dfs, p, "off", cash, None, None, 48 * 242,
            entry_mode="breakout", max_positions=max_positions,
            max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure,
            signal_overrides=overrides,
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
        )
        result.update({
            "strategy": definition["name"], "strategy_id": strategy_id,
            "strategy_version": definition["version"],
            "codes": list(dfs), "skipped": skipped,
            "data_ranges": data_ranges, "stock_linkage": stock_linkage,
            "execution": execution,
            "note": "共享现金组合回测；同时刻信号按放量强度降序、代码升序分配资金；信号收盘确认后下一可执行bar开盘成交。",
        })
        return result
    except (TypeError, ValueError) as exc:
        return err(f"融合组合回测参数不合法：{exc}")
    except Exception:
        log.exception("融合组合回测失败 strategy_id=%s", strategy_id)
        return err("融合组合回测失败，详情见服务端日志", 500)



@bp.post("/api/strategy/fusion/research/compare")
def strategy_fusion_research_compare(body: dict = Body(default={})):
    """对内置研究策略执行同资金、同成交模型的多选股×多交易策略组合回归。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        from stock_analysis import bonds, paper_watchlist, paper_strategy_presets
        spot = bonds.fetch_bond_spot()
        ranked = paper_watchlist.rank_watchlist_candidates(spot, limit=100)
        candidates = ranked.get("candidates") or []
        if len(candidates) < 2:
            return err("符合硬性风控和15分钟MACD红区要求的候选不足2只，无法进行多策略组合回归")
        selector_weights = {
            "bond_oversold_v1": {"rebound": 0.25, "kdj_15m": 0.25, "volume": 0.10, "premium": 0.15, "macd_acceleration_15m": 0.15, "stock_linkage_15m": 0.10},
            "bond_trend_accel": {"macd_acceleration_15m": 0.30, "macd_5m": 0.25, "bond_momentum": 0.15, "volume": 0.15, "liquidity": 0.10, "stock_linkage_15m": 0.05},
            "bond_open_strength": {"stock_strength": 0.25, "bond_momentum": 0.20, "volume": 0.20, "liquidity": 0.15, "macd_5m": 0.10, "macd_acceleration_15m": 0.10},
            "bond_stock_link": {"stock_linkage_15m": 0.35, "stock_strength": 0.25, "macd_5m": 0.15, "bond_momentum": 0.10, "liquidity": 0.10, "premium": 0.05},
            "bond_ma_pullback": {"kdj_15m": 0.25, "rebound": 0.20, "macd_acceleration_15m": 0.20, "premium": 0.15, "volume": 0.10, "liquidity": 0.10},
        }
        selector_maxima = {
            "liquidity": 15.0, "stock_strength": 12.0, "bond_momentum": 8.0,
            "premium": 12.0, "rebound": 10.0, "volume": 10.0,
            "kdj_15m": 12.0, "macd_acceleration_15m": 10.0,
            "macd_5m": 6.0, "stock_linkage_15m": 5.0,
        }
        cash = float(body.get("cash", 100000))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1000 <= cash <= 100_000_000 or not 1 <= max_positions <= 10:
            return err("初始资金或最大持仓数不合法")
        if not 0.01 <= max_position_pct <= 1 or not 0.01 <= max_total_exposure <= 1:
            return err("单券仓位或总仓位上限不合法")
        runs, failures = [], []
        for preset in paper_strategy_presets.PRESETS:
            strategy_id = preset["strategy_id"]
            weights = selector_weights[strategy_id]
            def selector_score(item):
                parts = item.get("score_parts") or {}
                return sum(
                    min(1.0, max(0.0, float(parts.get(key) or 0) / selector_maxima[key])) * weight
                    for key, weight in weights.items()
                )
            selected = sorted(candidates, key=lambda item: (-selector_score(item), str(item.get("code"))))[:10]
            codes = [str(item["code"]) for item in selected]
            if len(codes) < 2:
                failures.append({"strategy_id": strategy_id, "reason": "独立选股候选不足2只"})
                continue
            version = store.get_fusion_strategy(strategy_id)
            if not version:
                failures.append({"strategy_id": strategy_id, "reason": "内置策略版本尚未初始化"})
                continue
            portfolio = strategy_fusion_portfolio_run({
                "strategy_id": strategy_id, "version": int(version["version"]),
                "codes": codes, "cash": cash, "max_positions": max_positions,
                "max_position_pct": max_position_pct,
                "max_total_exposure": max_total_exposure,
            })
            if not isinstance(portfolio, dict) or not isinstance(portfolio.get("metrics"), dict):
                failures.append({"strategy_id": strategy_id,
                                 "reason": portfolio.get("error") if isinstance(portfolio, dict) else "组合回归未返回指标"})
                continue
            metrics = dict(portfolio["metrics"])
            metrics["closed_trades"] = int(metrics.get("trades") or 0)
            metrics["account_initial_cash"] = cash
            runs.append({
                "strategy_id": strategy_id, "strategy_version": int(version["version"]),
                "strategy_name": preset["name"],
                "selector_name": preset["name"] + "选股模型",
                "selected_codes": codes,
                "selected_candidates": [
                    {"code": item["code"], "name": item.get("name"),
                     "score": round(selector_score(item) * 100, 2),
                     "score_parts": item.get("score_parts")}
                    for item in selected
                ],
                "metrics": metrics,
                "sample_status": "可初步比较" if metrics["closed_trades"] >= 20 else "样本不足（少于20笔平仓）",
                "rank_eligible": metrics["closed_trades"] >= 20,
                "risk_adjusted_score": round(
                    float(metrics.get("total_return") or 0)
                    - abs(float(metrics.get("max_drawdown") or 0)), 4),
                "data_ranges": portfolio.get("data_ranges", {}),
                "skipped": portfolio.get("skipped", []),
                "trades": portfolio.get("trades", []),
                "equity": portfolio.get("equity", {}),
                "universe_model": "same_snapshot_strategy_specific_top10",
            })
        runs.sort(key=lambda item: (
            not item["rank_eligible"],
            -item["risk_adjusted_score"],
            -int(item["metrics"].get("closed_trades") or 0),
        ))
        for rank, item in enumerate(runs, 1):
            item["rank"] = rank
        return {
            "runs": runs, "failures": failures,
            "candidate_count": len(candidates),
            "candidate_as_of": ranked.get("as_of"),
            "candidate_rule_version": ranked.get("rule_version"),
            "comparison": {
                "initial_cash_per_strategy": cash, "max_positions": max_positions,
                "max_position_pct": max_position_pct,
                "max_total_exposure": max_total_exposure,
                "cost_model": "BOND_COST",
                "fill_rule": "signal_after_bar_close_next_executable_open",
                "ranking_rule": "total_return_minus_absolute_max_drawdown",
            },
            "caveat": "各策略在同一份当前候选快照上按不同权重独立选10只；历史价格区间来自本地可用分钟线。该实验尚非严格历史时点选股回放，不能消除幸存者偏差；组合撮合当前不模拟部分成交和成交量参与率，不能代替完整成交约束验收；必须结合历史股票池快照、完整成交模型和滚动样本外验证后才能判断策略优劣。",
        }
    except (TypeError, ValueError) as exc:
        return err(f"多策略横向回归参数不合法：{exc}")
    except Exception:
        log.exception("多策略横向回归失败")
        return err("多策略横向回归失败，详情见服务端日志", 500)


def _load_fusion_experiment_data(codes: list[str]):
    """统一读取融合实验所需的转债与正股5分钟行情。"""
    dfs, stock_dfs, skipped = {}, {}, []
    for code in codes:
        try:
            df = fetch_bond_kline(code, "5")
            if df is None or len(df) < 60:
                skipped.append(f"{code}:5分钟数据不足60根")
                continue
            dfs[code] = df
            stock_df = None
            try:
                stock_code = bond_stock_mapping(code).get("stock_code")
                if stock_code:
                    stock_df = fetch_stock_kline(stock_code, "5")
            except Exception:
                log.exception("读取融合实验正股行情失败 code=%s", code)
            stock_dfs[code] = stock_df
        except Exception:
            log.exception("读取融合实验转债行情失败 code=%s", code)
            skipped.append(f"{code}:行情读取失败")
    return dfs, stock_dfs, skipped


@bp.post("/api/strategy/fusion/ablation")
def strategy_fusion_ablation(body: dict = Body(default={})):
    """对保存策略执行同口径维度消融与组合对照。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(
            strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("消融实验至少选择2只可转债")
        execution = definition["execution"]
        dfs, stock_dfs, skipped = _load_fusion_experiment_data(codes)
        if len(dfs) < 2:
            return err(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = strategy_fusion.run_fusion_ablation(
            dfs, stock_dfs, list(dfs), definition["config"],
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
            max_variants=int(body.get("max_variants", 32)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "skipped": skipped,
        })
        return result
    except (TypeError, ValueError) as exc:
        return err(f"融合策略消融实验参数不合法：{exc}")
    except Exception:
        log.exception("融合策略消融实验失败 strategy_id=%s", strategy_id)
        return err("融合策略消融实验失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/market-regimes")
def strategy_fusion_market_regimes(body: dict = Body(default={})):
    """按前一已完成交易日的大盘状态比较融合策略表现。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(
            strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("市场状态分析至少选择2只可转债")
        index_code = str(body.get("index_code", "000001")).strip()
        if index_code not in ("000001", "399006"):
            return err("指数代码仅支持000001上证指数或399006创业板指")
        index_bars = fetch_index_kline(index_code, "daily")
        if index_bars is None or len(index_bars) < 30:
            return err(f"指数{index_code}日线数据不足30个交易日")
        dfs, stock_dfs, skipped = _load_fusion_experiment_data(codes)
        if len(dfs) < 2:
            return err(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        execution = definition["execution"]
        result = strategy_fusion.run_fusion_market_regime_analysis(
            dfs, stock_dfs, list(dfs), definition["config"], index_bars,
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "index_code": index_code,
            "skipped": skipped,
        })
        return result
    except (TypeError, ValueError) as exc:
        return err(f"市场状态分析参数不合法：{exc}")
    except Exception:
        log.exception("融合策略市场状态分析失败 strategy_id=%s", strategy_id)
        return err("市场状态分析失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/regime-matrix")
def strategy_fusion_regime_matrix(body: dict = Body(default={})):
    """执行市场状态×规律组合×风险画像×成本倍数的滚动样本外矩阵。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(
            strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("矩阵实验至少选择2只可转债")
        index_code = str(body.get("index_code", "000001")).strip()
        if index_code not in ("000001", "399006"):
            return err("指数代码仅支持000001上证指数或399006创业板指")
        index_bars = fetch_index_kline(index_code, "daily")
        if index_bars is None or len(index_bars) < 60:
            return err(f"指数{index_code}日线数据不足60个交易日")
        dfs, stock_dfs, skipped = _load_fusion_experiment_data(codes)
        if len(dfs) < 2:
            return err(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        execution = definition["execution"]
        result = strategy_fusion.run_fusion_regime_combination_matrix(
            dfs, stock_dfs, list(dfs), definition["config"], index_bars,
            cash=float(body.get("cash", execution["cash"])),
            max_variants=int(body.get("max_variants", 6)),
            n_splits=int(body.get("n_splits", 3)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "index_code": index_code,
            "skipped": skipped,
        })
        return result
    except (TypeError, ValueError) as exc:
        return err(f"市场状态融合矩阵参数不合法：{exc}")
    except Exception:
        log.exception("市场状态融合矩阵执行失败 strategy_id=%s", strategy_id)
        return err("市场状态融合矩阵执行失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/cost-stress")
def strategy_fusion_cost_stress(body: dict = Body(default={})):
    """固定策略、信号和数据不变，比较1.0/1.5/2.0倍佣金与滑点的成本敏感性。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("成本压力测试至少选择2只可转债")
        execution = definition["execution"]
        cash = float(body.get("cash", execution["cash"]))
        if not 1000 <= cash <= 100_000_000:
            return err("组合资金需在1000~1亿元之间")
        p = replace(BOND_MINUTE_PARAMS, stop_loss=float(execution["stop_loss"]),
                    take_profit=float(execution["take_profit"]))
        dfs, overrides, linkage, skipped, data_ranges = {}, {}, {}, [], {}
        for code in codes:
            df = fetch_bond_kline(code, "5")
            if df is None or len(df) < 60:
                skipped.append(f"{code}:5分钟数据不足60根")
                continue
            stock_df = None
            try:
                stock_code = bond_stock_mapping(code).get("stock_code")
                if stock_code:
                    stock_df = fetch_stock_kline(stock_code, "5")
            except Exception:
                log.exception("成本压力测试读取正股行情失败 code=%s", code)
            signals = strategy_fusion.build_fusion_signals(
                df, definition["config"], stock_bars=stock_df)
            prepared = signals["bars"].reset_index(drop=True)
            prepared["date"] = pd.to_datetime(prepared["datetime"]).dt.normalize()
            dfs[code] = prepared
            data_ranges[code] = [str(prepared["datetime"].iloc[0]), str(prepared["datetime"].iloc[-1])]
            overrides[code] = {
                "entry": signals["entry"].reset_index(drop=True).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
            linkage[code] = {
                "available": signals["stock_linkage_available"],
                "match_ratio": signals["stock_linkage_match_ratio"],
            }
        if len(dfs) < 2:
            return err(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        scenarios = []
        for multiplier in (1.0, 1.5, 2.0):
            stress_cost = replace(
                BOND_COST,
                commission=BOND_COST.commission * multiplier,
                min_commission=BOND_COST.min_commission * multiplier,
                slippage=BOND_COST.slippage * multiplier,
            )
            result = run_portfolio(
                dfs, p, "off", cash, None, None, 48 * 242,
                max_positions=max_positions, max_position_pct=max_position_pct,
                max_total_exposure=max_total_exposure, signal_overrides=overrides,
                max_hold_bars=int(execution["max_hold_bars"]),
                intraday_only=bool(execution.get("intraday_only", True)),
                cost=stress_cost,
            )
            scenarios.append({
                "cost_multiplier": multiplier,
                "commission": stress_cost.commission,
                "slippage": stress_cost.slippage,
                "metrics": result["metrics"],
                "trades": len(result["trades"]),
                "benchmark_buy_hold": result["significance"]["benchmark_buy_hold"],
                "max_exposure": result["account"]["max_exposure_seen"],
                "rejected_entries": result["account"]["rejected_entries"],
            })
        return {
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "codes": list(dfs),
            "skipped": skipped, "stock_linkage": linkage,
            "data_ranges": data_ranges, "scenarios": scenarios,
            "note": "各成本场景使用完全相同的历史行情和信号，仅按倍数提高佣金与滑点；不重新优化策略参数。",
        }
    except (TypeError, ValueError) as exc:
        return err(f"成本压力测试参数不合法：{exc}")
    except Exception:
        log.exception("融合策略成本压力测试失败 strategy_id=%s", strategy_id)
        return err("成本压力测试失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/walk-forward")
def strategy_fusion_walk_forward(body: dict = Body(default={})):
    """对已保存且冻结的融合策略执行滚动样本外组合验证。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    strategy_id = str(body.get("strategy_id", "")).strip()
    try:
        version = body.get("version")
        definition = store.get_fusion_strategy(strategy_id, int(version) if version is not None else None)
        if not definition:
            return err("未找到指定融合策略版本")
        codes, message = _parse_codes(body.get("codes", []), max_n=10)
        if message:
            return err(message)
        if len(codes) < 2:
            return err("滚动样本外验证至少选择2只可转债")
        execution = definition["execution"]
        dfs, stock_dfs, skipped = {}, {}, []
        for code in codes:
            try:
                df = fetch_bond_kline(code, "5")
                if df is None or len(df) < 60:
                    skipped.append(f"{code}:5分钟数据不足60根")
                    continue
                dfs[code] = df
                stock_df = None
                try:
                    stock_code = bond_stock_mapping(code).get("stock_code")
                    if stock_code:
                        stock_df = fetch_stock_kline(stock_code, "5")
                except Exception:
                    log.exception("滚动验证读取正股行情失败 code=%s", code)
                stock_dfs[code] = stock_df
            except Exception as exc:
                log.warning("滚动验证读取转债行情失败 code=%s error=%s", code, exc)
                skipped.append(f"{code}:行情读取失败")
        if len(dfs) < 2:
            return err(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = strategy_fusion.run_fusion_portfolio_walk_forward(
            dfs, stock_dfs, list(dfs), definition["config"],
            cash=float(body.get("cash", execution["cash"])),
            stop_loss=float(execution["stop_loss"]),
            take_profit=float(execution["take_profit"]),
            max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
            n_splits=int(body.get("n_splits", 4)),
            initial_history_ratio=float(body.get("initial_history_ratio", 0.5)),
            max_positions=int(body.get("max_positions", 5)),
            max_position_pct=float(body.get("max_position_pct", 0.2)),
            max_total_exposure=float(body.get("max_total_exposure", 0.95)),
        )
        result.update({
            "strategy_id": strategy_id, "strategy_version": definition["version"],
            "strategy_name": definition["name"], "codes": list(dfs),
            "skipped": skipped,
        })
        return result
    except (TypeError, ValueError) as exc:
        return err(f"融合策略滚动验证参数不合法：{exc}")
    except Exception:
        log.exception("融合策略滚动验证失败 strategy_id=%s", strategy_id)
        return err("融合策略滚动验证失败，详情见服务端日志", 500)


@bp.post("/api/strategy/optimize")
def strategy_optimize(body: dict = Body(default={})):
    """自动优化：网格/随机搜索 + 样本外验证 + 过拟合护栏（结果落库）。"""
    try:
        key = str(body.get("strategy", "")).strip()
        if key not in strategy_lab.STRATEGIES:
            return err(f"未知策略：{key or '（空）'}")
        spec = strategy_lab.STRATEGIES[key]
        if not spec.optimizable:
            return err(f"{spec.name} 只做统计验证，不支持自动优化")
        codes, e = _parse_codes(body.get("codes", ""), max_n=6)
        if e:
            return err(e)
        cash = float(body.get("cash", 100000))
        split = float(body.get("split", 0.7))
        if not 0.5 <= split <= 0.9:
            return err("训练占比 split 需在 0.5~0.9 之间")
        max_evals = int(body.get("max_evals", 60))
        max_evals = max(10, min(max_evals, 120))
        dfs, skipped = _load_strategy_dfs(spec, codes)
        if not dfs:
            return err(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        ctx_map = _strategy_ctx_map(spec, list(dfs), need_stock=(key in ("t0_turn", "daily_vol_breakout")))
        out = strategy_lab.optimize_spec(key, dfs, cash=cash, split=split,
                                         ctx_map=ctx_map, max_evals=max_evals)
        out["skipped"] = skipped
        if not out.get("error"):
            try:
                out["run_id"] = strategy_lab.save_opt_run(out, list(dfs))
            except Exception as exc:      # 落库失败不影响本次结果返回
                log.warning("优化结果落库失败：%s", exc)
        return out
    except ValueError as exc:
        return err(f"参数不合法：{exc}")
    except Exception:
        log.exception("策略优化失败")
        return err("策略优化失败，详情见服务端日志", 500)


@bp.post("/api/strategy/walk-forward")
def strategy_walk_forward(body: dict = Body(default={})):
    """滚动样本外验证：每个窗口只用历史训练段选参，再评估下一段。"""
    try:
        key = str(body.get("strategy", "")).strip()
        if key not in strategy_lab.STRATEGIES:
            return err(f"未知策略：{key or '（空）'}")
        spec = strategy_lab.STRATEGIES[key]
        if not spec.optimizable or spec.kind != "trade":
            return err(f"{spec.name} 不支持交易类 Walk-forward")
        codes, e = _parse_codes(body.get("codes", ""), max_n=6)
        if e:
            return err(e)
        cash = float(body.get("cash", 100000))
        n_splits = int(body.get("n_splits", 4))
        initial_train_ratio = float(body.get("initial_train_ratio", 0.5))
        max_evals = max(10, min(int(body.get("max_evals", 20)), 60))
        if cash < 1000:
            return err("资金需 >= 1000")
        if not 2 <= n_splits <= 8:
            return err("滚动窗口数需在2~8之间")
        if not 0.4 <= initial_train_ratio <= 0.8:
            return err("初始训练占比需在0.4~0.8之间")
        dfs, skipped = _load_strategy_dfs(spec, codes)
        if not dfs:
            return err(f"有效数据不足（跳过：{','.join(skipped) or '全部'}）")
        ctx_map = _strategy_ctx_map(
            spec, list(dfs), need_stock=(key in ("t0_turn", "daily_vol_breakout")))
        out = strategy_lab.walk_forward_spec(
            key, dfs, cash=cash, ctx_map=ctx_map, max_evals=max_evals,
            n_splits=n_splits, initial_train_ratio=initial_train_ratio)
        out["skipped"] = skipped
        return out
    except ValueError as exc:
        return err(f"参数不合法：{exc}")
    except Exception:
        log.exception("Walk-forward 验证失败")
        return err("Walk-forward 验证失败，详情见服务端日志", 500)


@bp.get("/api/strategy/history")
def strategy_history(limit: int = Query(default=20)):
    """最近的自动优化记录（推荐参数 vs 当前参数 + 护栏结论）。"""
    return {"runs": strategy_lab.list_opt_runs(limit)}


# ---- 兼容工具（避免顶层多余 import） ----

def pd_timestamp(day: str):
    import pandas as pd
    return pd.Timestamp(day)


def pd_isna(v):
    import pandas as pd
    return pd.isna(v)


@bp.get("/api/behavior/rules")
def behavior_rules():
    """返回系统内置波动规律定义及证据状态；不伪造个券画像或实时匹配结果。"""
    return behavior.registry_payload()


@bp.post("/api/strategy/fusion/live/evaluate")
def strategy_fusion_live_evaluate(body: dict = Body(...)):
    """实时策略候选评估：只给模拟交易准入建议，不连接券商。"""
    try:
        snapshot = body.get("snapshot", {})
        account = body.get("account", {})
        policy = body.get("policy", {})
        strategy_id = str(snapshot.get("strategy_id", ""))
        version = int(snapshot.get("strategy_version", 0))
        regime = str(snapshot.get("market_regime", "unknown"))
        approval = fusion_live.select_approved_variant(strategy_id, version, regime)
        if approval and str(snapshot.get("variant_key", "")) != approval["variant_key"]:
            approval = None
        result = fusion_live.evaluate_live_candidate(snapshot, account, policy, approval)
        if approval:
            result["selected_variant"] = approval
        event = {
            "event_type": "signal" if result["allowed"] else "risk_reject",
            "code": result["code"], "strategy_id": strategy_id,
            "strategy_version": version, "occurred_at": result["as_of"],
            "market_regime": regime, "signal_score": result["signal_score"],
            "price": snapshot.get("price"), "quantity": result["quantity"],
            "amount": result["estimated_amount"],
            "reason": ";".join(result["reasons"]),
            "decision": result,
        }
        result["event"] = fusion_live.record_paper_event(event)
        return result
    except (TypeError, ValueError) as exc:
        return err(f"实时策略评估参数不合法：{exc}")
    except Exception:
        log.exception("实时融合策略评估失败")
        return err("实时融合策略评估失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/live/approval")
def strategy_fusion_live_approval(body: dict = Body(...)):
    """人工批准/撤销某个策略版本在某市场状态下的模拟交易资格。

    批准受实盘门禁约束（模拟样本/胜率/单笔均亏），不达标默认拒绝；
    force=true 可显式越权（evidence 留痕）。
    """
    try:
        result = fusion_live.approve_live_variant(
            str(body.get("strategy_id", "")), int(body.get("version", 0)),
            str(body.get("regime", "")), str(body.get("variant_key", "")),
            str(body.get("risk_profile", "")), body.get("evidence", {}),
            bool(body.get("approved", False)),
            force=bool(body.get("force", False)),
        )
        return result
    except (TypeError, ValueError) as exc:
        return err(f"策略批准参数不合法：{exc}")


@bp.post("/api/strategy/fusion/paper/event")
def strategy_fusion_paper_event(body: dict = Body(...)):
    """记录模拟成交/退出事件，事件只追加不覆盖。"""
    try:
        return fusion_live.record_paper_event(body)
    except (TypeError, ValueError) as exc:
        return err(f"模拟交易事件参数不合法：{exc}")


@bp.get("/api/strategy/fusion/paper/engine/status")
def strategy_fusion_paper_engine_status():
    """模拟扫描/撮合引擎状态；引擎停止时也提供启动前创业板环境检查。"""
    status = fusion_paper_engine.paper_engine.status()
    if not status.get("growth_index_gate"):
        status["growth_index_gate"] = fusion_paper_engine.growth_index_market_gate()
    status["preflight"] = fusion_paper_engine.get_paper_preflight(status["growth_index_gate"])
    return status


@bp.get("/api/strategy/fusion/paper/summary")
def strategy_fusion_paper_summary(strategy_id: str | None = Query(default=None)):
    try:
        return fusion_live.paper_summary(strategy_id)
    except Exception:
        log.exception("模拟交易汇总失败")
        return err("模拟交易汇总失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/paper/compare")
def strategy_fusion_paper_compare(body: dict = Body(...)):
    """比较模拟交易已实现盈亏与同策略样本外基准；不把口径不一致的数据强行相减。"""
    try:
        strategy_id = str(body.get("strategy_id", "")).strip()
        if not strategy_id:
            return err("缺少strategy_id")
        summary = fusion_live.paper_summary(strategy_id)
        conn = store.connect()
        exits = conn.execute(
            "SELECT COUNT(*),COALESCE(SUM(pnl),0) FROM fusion_paper_event "
            "WHERE strategy_id=? AND event_type='exit' AND pnl IS NOT NULL",
            (strategy_id,),
        ).fetchone()
        benchmark = body.get("oos_benchmark")
        if not isinstance(benchmark, dict) or benchmark.get("return") is None:
            return {"strategy_id": strategy_id, "paper_exit_count": exits[0],
                    "paper_realized_pnl": round(float(exits[1]), 2),
                    "benchmark_comparison": None,
                    "note": "请提供同一策略版本、相同观察区间和相同资金口径的样本外基准后再比较。"}
        return {
            "strategy_id": strategy_id, "paper_exit_count": exits[0],
            "paper_realized_pnl": round(float(exits[1]), 2),
            "oos_benchmark": benchmark,
            "benchmark_comparison": {
                "paper_return": body.get("paper_return"),
                "oos_return": benchmark.get("return"),
                "paper_drawdown": body.get("paper_drawdown"),
                "oos_drawdown": benchmark.get("max_drawdown"),
                "same_basis_required": True,
            },
            "note": "只有资金、成本、标的池、观察区间和成交口径一致时，差值才可解释为策略退化/改善。",
        }
    except Exception:
        log.exception("模拟交易与样本外基准对照失败")
        return err("模拟交易对照失败，详情见服务端日志", 500)



@bp.get("/api/strategy/fusion/live/selection")
def strategy_fusion_live_selection(strategy_id: str, version: int, regime: str):
    """按当前市场状态查找已批准规律组合；不批准或版本不匹配时明确返回不可交易。"""
    try:
        if regime not in ("bull", "sideways", "bear", "high_risk"):
            return err("市场状态不合法")
        selected = fusion_live.select_approved_variant(strategy_id, version, regime)
        if not selected:
            return {"approved": False, "strategy_id": strategy_id,
                    "version": version, "regime": regime,
                    "reason": "该策略版本在当前市场状态下没有已批准组合"}
        return {"approved": True, "strategy_id": strategy_id,
                "version": version, "regime": regime, "selection": selected}
    except Exception:
        log.exception("动态规律组合匹配失败")
        return err("动态规律组合匹配失败", 500)


@bp.post("/api/strategy/fusion/paper/position/open")
def strategy_fusion_paper_position_open(body: dict = Body(...)):
    """创建模拟持仓；只记录模拟成交，不触发真实交易。"""
    try:
        result = fusion_live.open_paper_position(
            str(body.get("strategy_id", "")), int(body.get("version", 0)),
            str(body.get("code", "")), str(body.get("market_regime", "")),
            str(body.get("variant_key", "")), str(body.get("occurred_at", "")),
            float(body.get("price", 0)), int(body.get("quantity", 0)),
            float(body.get("fee", 0)),
        )
        return result
    except (TypeError, ValueError) as exc:
        return err(f"模拟开仓失败：{exc}")
    except Exception:
        log.exception("模拟开仓失败")
        return err("模拟开仓失败", 500)


@bp.post("/api/strategy/fusion/paper/position/exit-order")
def strategy_fusion_paper_position_exit_order(body: dict = Body(...)):
    """创建模拟持仓卖出委托；由后续已完成分钟Bar撮合。"""
    try:
        return fusion_live.enqueue_paper_exit_order(
            str(body.get("position_id", "")), str(body.get("signal_at", "")),
            str(body.get("expires_at", "")),
            int(body["quantity"]) if body.get("quantity") is not None else None,
            str(body.get("reason", "手动退出")),
        )
    except (TypeError, ValueError) as exc:
        return err(f"创建模拟卖出委托失败：{exc}")
    except Exception:
        log.exception("创建模拟卖出委托失败")
        return err("创建模拟卖出委托失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/paper/position/close")
def strategy_fusion_paper_position_close(body: dict = Body(...)):
    """平掉指定模拟持仓并计算费用后盈亏。"""
    try:
        return fusion_live.close_paper_position(
            str(body.get("position_id", "")), str(body.get("occurred_at", "")),
            float(body.get("price", 0)), float(body.get("fee", 0)),
            str(body.get("reason", "策略退出")),
        )
    except (TypeError, ValueError) as exc:
        return err(f"模拟平仓失败：{exc}")
    except Exception:
        log.exception("模拟平仓失败")
        return err("模拟平仓失败", 500)


@bp.get("/api/strategy/fusion/paper/degradation-alerts")
def strategy_fusion_paper_degradation_alerts(
    strategy_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    try:
        return fusion_paper_engine.list_paper_degradation_alerts(strategy_id, limit)
    except Exception:
        log.exception("模拟策略退化告警查询失败")
        return err("模拟策略退化告警查询失败", 500)


@bp.get("/api/strategy/fusion/manual/accounts")
def strategy_fusion_manual_paper_accounts():
    """查询独立手动模拟账户，不混入策略模拟账本。"""
    try:
        return fusion_live.list_manual_paper_accounts()
    except Exception:
        log.exception("手动模拟账户查询失败")
        return err("手动模拟账户查询失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/manual/accounts")
def strategy_fusion_manual_paper_account_create(body: dict = Body(...)):
    """创建手动模拟账户；仅初始化虚拟资金，不触发真实交易。"""
    try:
        return fusion_live.create_manual_paper_account(
            str(body.get("account_name", "")), body.get("initial_cash", 1_000_000)
        )
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("手动模拟账户创建失败")
        return err("手动模拟账户创建失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/manual/accounts/{account_id}")
def strategy_fusion_manual_paper_account_detail(account_id: str):
    try:
        return fusion_live.get_manual_paper_account(account_id)
    except ValueError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("手动模拟账户明细查询失败")
        return err("手动模拟账户明细查询失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/orders")
def strategy_fusion_paper_orders(
    strategy_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
):
    """查询模拟委托生命周期；只读，不触发撮合或真实交易。"""
    try:
        return fusion_live.list_paper_orders(strategy_id, limit)
    except Exception:
        log.exception("模拟委托查询失败")
        return err("模拟委托查询失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/orders/{order_id}/trace")
def strategy_fusion_paper_order_trace(order_id: str):
    try:
        return fusion_live.get_paper_order_trace(order_id)
    except ValueError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("模拟委托统一追踪查询失败")
        return err("模拟委托统一追踪查询失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/orders/{order_id}/events")
def strategy_fusion_paper_order_events(order_id: str):
    try:
        return fusion_live.list_paper_order_events(order_id)
    except Exception:
        log.exception("模拟委托生命周期事件查询失败")
        return err("模拟委托生命周期事件查询失败", 500)


@bp.post("/api/strategy/fusion/paper/orders/{order_id}/cancel")
def strategy_fusion_paper_order_cancel(order_id: str, body: dict = Body(default={})):
    try:
        return fusion_live.cancel_paper_order(
            order_id, str(body.get("reason") or "用户取消模拟委托")
        )
    except ValueError as exc:
        return err(str(exc), 400)
    except Exception:
        log.exception("模拟委托撤销失败")
        return err("模拟委托撤销失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/positions")
def strategy_fusion_paper_positions(strategy_id: str | None = Query(default=None)):
    try:
        return fusion_live.list_paper_positions(strategy_id)
    except Exception:
        log.exception("模拟持仓查询失败")
        return err("模拟持仓查询失败", 500)


@bp.post("/api/strategy/fusion/paper/order")
def strategy_fusion_paper_order(body: dict = Body(...)):
    """创建已获批准策略的待撮合模拟委托，等待信号之后的行情bar。"""
    try:
        return fusion_live.enqueue_paper_order(
            str(body.get("strategy_id", "")), int(body.get("version", 0)),
            str(body.get("code", "")), str(body.get("market_regime", "")),
            str(body.get("variant_key", "")), str(body.get("signal_at", "")),
            str(body.get("expires_at", "")), int(body.get("quantity", 0)),
        )
    except (TypeError, ValueError) as exc:
        return err(f"创建模拟委托失败：{exc}")
    except Exception:
        log.exception("创建模拟委托失败")
        return err("创建模拟委托失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/paper/order/fill")
def strategy_fusion_paper_order_fill(body: dict = Body(...)):
    """登记行情适配器确认的模拟部分/全部成交；成交bar必须晚于信号bar。"""
    try:
        return fusion_live.apply_paper_fill(
            str(body.get("order_id", "")), str(body.get("bar_at", "")),
            float(body.get("price", 0)), int(body.get("quantity", 0)),
            float(body.get("fee", 0)), float(body.get("slippage", 0)),
            volume_metadata=body.get("volume_metadata"),
            bar_volume=body.get("bar_volume"),
            max_participation=float(body.get("max_participation", 0.05)),
            bar_period=str(body.get("bar_period", "1")),
        )
    except (TypeError, ValueError) as exc:
        return err(f"模拟委托成交失败：{exc}")
    except Exception:
        log.exception("模拟委托成交失败")
        return err("模拟委托成交失败，详情见服务端日志", 500)


# ---------------- 日内组合一键回测（2026-11-20，subprocess 跑研究脚本） ----------------

@bp.post("/api/backtest/intraday-combo/run")
def intraday_combo_run():
    """启动全市场日内组合回测（单飞，后台 5~15 分钟）。"""
    try:
        from stock_analysis import intraday_combo_job
        return intraday_combo_job.run()
    except ValueError as e:
        return err(str(e))
    except Exception as exc:
        log.exception("日内组合回测启动失败")
        return err(str(exc))


@bp.get("/api/backtest/intraday-combo/status")
def intraday_combo_status():
    from stock_analysis import intraday_combo_job
    return intraday_combo_job.status()


@bp.get("/api/backtest/intraday-combo/report")
def intraday_combo_report():
    """合成组合报告（macd_only 50% + strong 50% 等权账本）。"""
    try:
        from stock_analysis import intraday_combo_job
        return intraday_combo_job.report()
    except ValueError as e:
        return err(str(e))
    except Exception as exc:
        log.exception("日内组合报告读取失败")
        return err(str(exc))


@bp.post("/api/strategy/fusion/paper/parity")
def compare_historical_and_live_paper(body: dict = Body(...)):
    """同一策略版本/转债/历史区间对比实时模拟与历史回归的信号、Bar成交、费用和已实现盈亏。"""
    try:
        request_body = dict(body)
        strategy_id = str(request_body.get("strategy_id") or "")
        strategy_version = int(request_body.get("strategy_version") or 0)
        from stock_analysis import paper_methods
        method = next((item for item in paper_methods.list_methods()["methods"]
                       if item["strategy_id"] == strategy_id
                       and int(item["strategy_version"]) == strategy_version), None)
        if method:
            request_body.update({
                "initial_cash": method["initial_cash"],
                "max_position_quantity": method["max_position_quantity"],
                "max_single_position_ratio": method["max_single_position_ratio"],
                "max_total_exposure": method["max_total_exposure"],
                "max_daily_loss_ratio": method["max_daily_loss_ratio"],
                "max_trade_risk_ratio": method["max_trade_risk_ratio"],
            })
        result = run_shared_strategy_regression(request_body)
        if not isinstance(result, dict) or "metrics" not in result:
            return result
        strategy = result.get("strategy") or {}
        strategy_id = str(strategy.get("strategy_id") or body.get("strategy_id") or "")
        version = int(strategy.get("strategy_version") or body.get("strategy_version") or 0)
        code = str(body.get("code") or "")
        start_at = pd.Timestamp(result["data_range"][0])
        end_at = pd.Timestamp(result["data_range"][1])
        if start_at.tzinfo is None:
            start_at = start_at.tz_localize("Asia/Shanghai")
        if end_at.tzinfo is None:
            end_at = end_at.tz_localize("Asia/Shanghai")
        start_utc, end_utc = start_at.tz_convert("UTC").isoformat(), end_at.tz_convert("UTC").isoformat()
        conn = store.connect()
        live_rows = conn.execute(
            """SELECT o.side,o.signal_at,f.bar_at,f.price,f.quantity,f.fee,f.slippage
               FROM fusion_paper_fill f JOIN fusion_paper_order o ON o.order_id=f.order_id
               WHERE o.strategy_id=? AND o.strategy_version=? AND o.code=?
                 AND f.bar_at>=? AND f.bar_at<=?
               ORDER BY f.bar_at""",
            (strategy_id, version, code, start_utc, end_utc),
        ).fetchall()
        live_fills = []
        for row in live_rows:
            side, signal_at, bar_at, price, quantity, fee, slip = row
            reference = float(price)
            slip = float(slip or 0)
            effective = reference * (1 - slip if side == "SELL" else 1 + slip)
            live_fills.append({
                "side": side, "signal_at": signal_at, "bar_at": bar_at, "reference_price": reference,
                "effective_price": effective, "quantity": int(quantity),
                "fee": float(fee or 0), "slippage": slip,
            })
        historical_fills = result.get("fill_records") or []

        def utc_stamp(value):
            stamp = pd.Timestamp(value)
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("Asia/Shanghai")
            return stamp.tz_convert("UTC").isoformat()

        # 逐笔匹配、未匹配样本和执行差异统一由共享比较器处理。
        from stock_analysis.paper_parity import compare_fill_records
        fill_comparison = compare_fill_records(historical_fills, live_fills)
        matched = fill_comparison.get("matched") or []
        unmatched_historical = fill_comparison.get("unmatched_historical") or []
        unmatched_live = fill_comparison.get("unmatched_live") or []
        live_exit = conn.execute(
            """SELECT COALESCE(SUM(pnl),0),COUNT(*) FROM fusion_paper_event
               WHERE strategy_id=? AND strategy_version=? AND code=? AND event_type='exit'
                 AND occurred_at>=? AND occurred_at<=?""",
            (strategy_id, version, code, start_utc, end_utc),
        ).fetchone()
        live_realized = float(live_exit[0] or 0)
        historical_realized = sum(float(item.get("pnl") or 0) for item in result.get("trades") or [])
        historical_fees = sum(float(item.get("fee") or 0) for item in historical_fills)
        live_fees = sum(float(item.get("fee") or 0) for item in live_fills)
        historical_quantity = sum(int(item.get("quantity") or 0) for item in historical_fills)
        live_quantity = sum(int(item.get("quantity") or 0) for item in live_fills)
        live_signal_rows = conn.execute(
            """SELECT event_type,occurred_at,payload_json FROM fusion_paper_event
               WHERE strategy_id=? AND strategy_version=? AND code=?
                 AND event_type IN ('signal','risk_reject')
                 AND occurred_at>=? AND occurred_at<=? ORDER BY occurred_at""",
            (strategy_id, version, code, start_utc, end_utc),
        ).fetchall()
        live_signal_keys = set()
        for event_type, occurred_at, payload_json in live_signal_rows:
            try:
                payload = json.loads(payload_json or "{}")
            except (TypeError, ValueError):
                payload = {}
            decision = payload.get("decision") or {}
            action = (decision.get("behavior") or {}).get("action") or decision.get("action")
            if action in ("BUY", "SELL"):
                live_signal_keys.add((action, utc_stamp(occurred_at)))
        historical_signal_keys = {
            (item.get("action"), utc_stamp(item["signal_at"]))
            for item in result.get("signal_records", [])
            if item.get("action") in ("BUY", "SELL") and item.get("signal_at")
        }
        matched_signals = sorted(live_signal_keys & historical_signal_keys)
        has_live_samples = bool(live_fills or live_signal_rows)
        fill_parity = (
            len(matched) == len(historical_fills) == len(live_fills)
            and not unmatched_historical and not unmatched_live
            and all(item["quantity_equal"] and abs(item["price_diff"]) < 1e-6
                    and abs(item["fee_diff"]) < 0.01 for item in matched)
        )
        signal_parity = live_signal_keys == historical_signal_keys
        status = "no_live_samples" if not has_live_samples else (
            "matched" if fill_parity and signal_parity
            and abs(live_realized - historical_realized) < 0.01 else "divergent"
        )
        return {
            "status": status, "strategy_id": strategy_id,
            "strategy_version": version, "code": code,
            "data_range": result["data_range"],
            "live": {
                "signal_count": len(live_signal_keys),
                "risk_reject_count": sum(1 for row in live_signal_rows if row[0] == "risk_reject"),
                "fill_count": len(live_fills),
                "filled_quantity": live_quantity, "fees": round(live_fees, 4),
                "realized_pnl": round(live_realized, 4), "closed_exit_events": int(live_exit[1]),
            },
            "historical": {
                "signal_count": len(historical_signal_keys), "fill_count": len(historical_fills),
                "filled_quantity": historical_quantity, "fees": round(historical_fees, 4),
                "realized_pnl": round(historical_realized, 4),
                "final_equity": result["metrics"].get("final_equity"),
            },
            "comparison": {
                "matched_signal_count": len(matched_signals),
                "signal_parity": signal_parity,
                "matched_fill_count": len(matched),
                "unmatched_historical_fill_count": len(unmatched_historical),
                "unmatched_live_fill_count": len(unmatched_live),
                "fee_diff": round(live_fees - historical_fees, 4),
                "realized_pnl_diff": round(live_realized - historical_realized, 4),
                "fills": matched[:100],
                "fill_comparison": fill_comparison,
            },
            "execution_model": result.get("execution_model"),
            "notes": [
                "匹配键为委托方向和成交Bar时间；价格、数量、费用逐笔比较。",
                "只有相同策略ID/版本、债券和历史区间内的实时模拟成交才参与比较。",
                "实时模拟若在不同时间运行、使用不同策略批准状态或不同行情版本，差异不等于运行时算法错误。",
                "no_live_samples表示该区间没有可比实时样本，不代表策略通过一致性验收。",
            ],
        }
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("历史/实时模拟一致性比较失败")
        return err(f"历史/实时模拟一致性比较失败：{exc}", 500)


@bp.get("/api/strategy/loop/overview")
def strategy_loop_overview():
    """策略闭环驾驶舱聚合（选债→交易→模拟验证→实盘门禁，一屏总览）。

    数据源全部为已缓存/本地库的轻量读：宏观快照、多因子选债、T+0 池状态、
    模拟业绩、退化警报、审批与门禁、selfopt 最优变体、实盘持仓。整体 60s TTL。
    """
    from stock_analysis.store import ttl as _ttl
    from stock_analysis import fusion_paper_engine, macro, selfopt, t0
    from stock_analysis import fusion_live
    from stock_analysis.trading import manager as trade_manager

    def _build() -> dict:
        out: dict = {"as_of": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")}
        # 1) 宏观选债（闸门 + 精选池）
        try:
            snap = macro.macro_snapshot()
            picked = macro.select_bonds(top_n=10, macro=snap)
            out["macro"] = snap
            out["macro_pool"] = picked
        except Exception as exc:
            out["macro"] = {"error": str(exc)[:120]}
            out["macro_pool"] = {"error": str(exc)[:120]}
        # 2) 微观执行（T+0 扫描池状态）
        try:
            with t0._state_lock:
                last_scan, last_signals, vol_rank = t0._state.get("last_scan"), \
                    t0._state.get("last_signals", []), t0._state.get("volume_rank", [])
            macro_cache = t0._macro_pool_cache
            out["t0"] = {"last_scan": last_scan, "signal_count": len(last_signals or []),
                         "last_signals": (last_signals or [])[:8],
                         "volume_rank": (vol_rank or [])[:8],
                         "macro_regime": macro_cache[1] if macro_cache else None,
                         "macro_pool_codes": macro_cache[2] if macro_cache else []}
        except Exception as exc:
            out["t0"] = {"error": str(exc)[:120]}
        # 3) 模拟验证（业绩 + 退化警报）
        try:
            out["paper"] = fusion_live.paper_summary()
            out["degradation"] = fusion_paper_engine.list_paper_degradation_alerts(None, 10)
        except Exception as exc:
            out["paper"] = {"error": str(exc)[:120]}
            out["degradation"] = []
        # 4) 审批与门禁
        try:
            conn = store.connect()
            rows = conn.execute(
                "SELECT DISTINCT strategy_id FROM fusion_live_approval WHERE approved=1").fetchall()
            approvals = []
            for (sid,) in rows:
                gate = fusion_live.approval_gate(sid)
                approvals.append({"strategy_id": sid, "gate": gate})
            out["approvals"] = approvals
        except Exception:
            out["approvals"] = []
        # 5) selfopt 当前最优变体 + 实盘持仓摘要
        try:
            out["selfopt_best"] = selfopt.best_variant()
        except Exception:
            out["selfopt_best"] = None
        try:
            positions = trade_manager.list_positions("live")
            out["live_positions"] = [{"code": p["code"], "name": p.get("name"),
                                      "num": p["num"], "pnl_pct": p.get("pnl_pct")}
                                     for p in positions if p.get("num", 0) > 0]
        except Exception:
            out["live_positions"] = []
        return out

    try:
        return _ttl("strategy_loop_overview", 60, _build)
    except Exception:
        log.exception("策略闭环总览聚合失败")
        return err("策略闭环总览聚合失败，详情见服务端日志", 500)


# ---------------- 模拟引擎控制 + 回测任务入库（闭环操作化） ----------------

@bp.post("/api/strategy/fusion/paper/watchlist/auto-refresh")
def strategy_fusion_paper_watchlist_auto_refresh():
    """按当前全市场行情自动筛选并保存10只监控转债。"""
    try:
        from stock_analysis import paper_watchlist
        return paper_watchlist.ensure_daily_auto_watchlist(force=True)
    except Exception:
        log.exception("自动更新模拟监控池失败")
        return err("自动更新监控池失败：请检查行情快照和本地分钟线覆盖", 503)


@bp.post("/api/strategy/fusion/paper/engine/start")
def strategy_fusion_paper_engine_start():
    """启动融合策略模拟引擎（自动选债、扫描已批准策略并生成模拟委托）。"""
    try:
        from stock_analysis import paper_watchlist
        auto_watchlist = paper_watchlist.ensure_daily_auto_watchlist()
        preflight = fusion_paper_engine.get_paper_preflight()
        if not preflight.get("engine_can_run"):
            return err("模拟引擎启动检查失败：" + "；".join(preflight.get("blocking_reasons") or ["检查数据不可用"]), 503)
        started = fusion_paper_engine.paper_engine.start()
        return {
            "ok": started, "running": fusion_paper_engine.paper_engine.status().get("running"),
            "preflight": preflight,
            "mode": preflight.get("mode"),
            "entry_allowed": preflight.get("entry_allowed"),
        }
    except Exception as exc:
        log.exception("模拟引擎启动失败")
        return err(f"模拟引擎启动失败：{exc}", 500)


@bp.post("/api/strategy/fusion/paper/engine/stop")
def strategy_fusion_paper_engine_stop():
    """停止融合策略模拟引擎。"""
    try:
        stopped = fusion_paper_engine.paper_engine.stop()
        return {"ok": stopped, "running": fusion_paper_engine.paper_engine.status().get("running")}
    except Exception as exc:
        log.exception("模拟引擎停止失败")
        return err(f"模拟引擎停止失败：{exc}", 500)


_BT_RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS backtest_run (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL,
  strategy TEXT, codes TEXT, period TEXT,
  total_ret REAL, max_dd REAL, win_rate REAL, trades INTEGER, sharpe REAL,
  detail_json TEXT
);
"""


def _record_backtest_run(kind: str, codes: str, period: str, metrics: dict,
                         strategy: str | None = None, detail: dict | None = None):
    """回测任务结果入库（闭环第④步：每个回测任务可回看对比，表格呈现）。失败不影响回测返回。"""
    try:
        conn = store.connect()
        conn.executescript(_BT_RUN_SCHEMA)
        m = metrics or {}
        conn.execute(
            "INSERT INTO backtest_run(ts,kind,strategy,codes,period,total_ret,max_dd,win_rate,trades,sharpe,detail_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"), kind, strategy, codes[:200], period,
             float(m.get("total_return") or 0), float(m.get("max_drawdown") or 0),
             float(m.get("win_rate") or 0), int(m.get("trades") or 0),
             float(m.get("sharpe") or 0),
             json.dumps(detail or {}, ensure_ascii=False, default=str)[:4000]))
        conn.commit()
    except Exception:
        log.exception("回测任务入库失败（不影响回测结果）")


@bp.get("/api/backtest/runs")
def backtest_runs(limit: int = Query(default=50, ge=1, le=200)):
    """最近回测任务结果（表格呈现：策略/标的/周期/收益/回撤/胜率/笔数/时间）。"""
    try:
        conn = store.connect()
        conn.executescript(_BT_RUN_SCHEMA)
        rows = conn.execute(
            "SELECT id,ts,kind,strategy,codes,period,total_ret,max_dd,win_rate,trades,sharpe "
            "FROM backtest_run ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        cols = ("id", "ts", "kind", "strategy", "codes", "period",
                "total_ret", "max_dd", "win_rate", "trades", "sharpe")
        return {"runs": [dict(zip(cols, r)) for r in rows]}
    except Exception as exc:
        log.exception("回测任务列表读取失败")
        return err(f"回测任务列表读取失败：{exc}", 500)


@bp.get("/api/backtest/runs/{run_id}")
def backtest_run_detail(run_id: int):
    """读取单次历史实验的完整验证报告快照。"""
    try:
        conn = store.connect()
        conn.executescript(_BT_RUN_SCHEMA)
        row = conn.execute(
            """SELECT id,ts,kind,strategy,codes,period,total_ret,max_dd,win_rate,
                      trades,sharpe,detail_json
               FROM backtest_run WHERE id=?""", (int(run_id),)
        ).fetchone()
        if not row:
            return err("历史实验记录不存在")
        keys = ("id", "ts", "kind", "strategy", "codes", "period",
                "total_ret", "max_dd", "win_rate", "trades", "sharpe")
        result = dict(zip(keys, row[:11]))
        try:
            result["report"] = json.loads(row[11] or "{}")
        except (TypeError, ValueError):
            result["report"] = {}
            result["report_integrity"] = "invalid_json"
        return result
    except Exception as exc:
        log.exception("历史实验报告读取失败 id=%s", run_id)
        return err(f"历史实验报告读取失败：{exc}", 500)


@bp.post("/api/strategy/fusion/regression/run")
def run_shared_strategy_regression(body: dict = Body(...)):
    """用与实时模拟相同的策略运行时执行历史逐Bar回归。"""
    try:
        code = str(body.get("code", "")).strip()
        error = code_error(code)
        if error:
            return err(error)
        strategy_id = str(body.get("strategy_id", "")).strip()
        version = int(body.get("strategy_version", 0))
        if not strategy_id or version < 1:
            return err("必须指定有效的策略ID和版本")
        definition = store.get_fusion_strategy(strategy_id, version)
        if not definition:
            return err("策略版本不存在")
        bond_1m = fetch_bond_kline(code, "1")
        if bond_1m is None or bond_1m.empty:
            return err("该转债没有可用的1分钟历史行情")
        start = body.get("start")
        end = body.get("end")
        start_at = pd.Timestamp(start) if start else None
        end_at = pd.Timestamp(end) if end else None
        if end_at is not None and len(str(end).strip()) == 10:
            end_at = end_at + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        if start_at is not None and end_at is not None and start_at > end_at:
            return err("回归开始时间不能晚于结束时间")
        if start_at is not None:
            bond_1m = bond_1m[pd.to_datetime(bond_1m["datetime"]) >= start_at]
        if end_at is not None:
            bond_1m = bond_1m[pd.to_datetime(bond_1m["datetime"]) <= end_at]
        if len(bond_1m) < 60:
            return err(f"回归区间内1分钟行情不足60根：{len(bond_1m)}")
        stock_1m = None
        try:
            mapping = bond_stock_mapping(code)
            stock_code = mapping.get("stock_code")
            if stock_code:
                stock_1m = fetch_stock_kline(stock_code, "1")
        except Exception:
            stock_1m = None
        try:
            market_5m = fetch_index_kline("399006", "5")
            market_15m = fetch_index_kline("399006", "15")
        except Exception:
            market_5m = None
            market_15m = None
        try:
            previous_day = fetch_bond_kline(code, "15")
        except Exception:
            previous_day = None
        daily_bars = fetch_bond_daily(code)
        profile = store.connect().execute(
            "SELECT listing_date,status FROM bond_profile WHERE code=?", (code,)
        ).fetchone()
        listing_date, bond_status = (profile[0], profile[1]) if profile else (None, None)
        if not definition.get("config"):
            return err("策略配置为空，无法执行统一回归")
        execution = definition.get("execution") or {}
        risk = definition.get("risk") or {}
        strategy_max_quantity = int(execution.get("paper_quantity") or 0)
        if strategy_max_quantity < 50:
            return err("该策略未配置有效的分批模拟仓位上限paper_quantity（至少50张）")
        # 历史回归默认复用实时模拟操盘手法的资金、仓位和风险预算。
        from stock_analysis import paper_methods
        paper_methods.ensure_schema()
        method_config = store.connect().execute(
            """SELECT initial_cash,max_position_quantity,max_single_position_ratio,
                      max_total_exposure,max_daily_loss_ratio,max_trade_risk_ratio
               FROM fusion_paper_method_config
               WHERE strategy_id=? AND strategy_version=?""",
            (strategy_id, version),
        ).fetchone()
        configured_quantity = int(method_config[1]) if method_config else strategy_max_quantity
        max_position_quantity = int(body.get("max_position_quantity", configured_quantity))
        if max_position_quantity < 50 or max_position_quantity > strategy_max_quantity:
            return err("回归最大持仓张数必须至少50张且不能超过策略版本paper_quantity")
        initial_cash = float(body.get(
            "initial_cash", method_config[0] if method_config else 100_000))
        if not 1_000 <= initial_cash <= 100_000_000:
            return err("回归初始资金需在1000至1亿元之间")
        stop_loss_pct = execution.get("stop_loss_pct", risk.get("stop_loss_pct"))
        if stop_loss_pct is None:
            return err("该策略未配置止损比例，无法按实盘相同的单笔风险预算进行历史回归")
        max_single_position_ratio = float(body.get(
            "max_single_position_ratio", method_config[2] if method_config else 0.5))
        max_total_exposure = float(body.get(
            "max_total_exposure", method_config[3] if method_config else 0.5))
        max_daily_loss_ratio = float(body.get(
            "max_daily_loss_ratio", method_config[4] if method_config else 0.03))
        max_trade_risk_ratio = float(body.get(
            "max_trade_risk_ratio", method_config[5] if method_config else 0.02))
        result = run_intraday_regression(
            bond_1m, stock_1m=stock_1m, market_5m=market_5m,
            market_15m=market_15m,
            previous_day=previous_day, daily_bars=daily_bars,
            listing_date=listing_date, bond_status=bond_status,
            strategy_config=definition.get("config") or {},
            max_position_quantity=max_position_quantity, initial_cash=initial_cash,
            commission=float(body.get("commission", BOND_COST.commission)),
            min_commission=float(body.get("min_commission", BOND_COST.min_commission)),
            slippage=float(body.get("slippage", BOND_COST.slippage)),
            lot_size=10, max_participation=float(body.get("max_participation", 0.05)),
            stop_loss_pct=float(stop_loss_pct),
            max_single_position_ratio=max_single_position_ratio,
            max_total_exposure=max_total_exposure,
            max_daily_loss_ratio=max_daily_loss_ratio,
            max_trade_risk_ratio=max_trade_risk_ratio,
            step_minutes=int(body.get("step_minutes", 5)),
        )
        result["strategy"] = {
            "strategy_id": strategy_id, "strategy_version": version,
            "name": definition.get("name"),
            "rule_version": "intraday_v1",
            "paper_account_id": f"{strategy_id}@{version}",
        }
        risk_override_keys = {
            "initial_cash", "max_position_quantity", "max_single_position_ratio",
            "max_total_exposure", "max_daily_loss_ratio", "max_trade_risk_ratio",
        }
        result["execution_model"]["configuration_source"] = (
            "saved_live_method_with_request_overrides"
            if method_config and any(key in body for key in risk_override_keys)
            else "saved_live_method"
            if method_config else "strategy_defaults"
        )
        result["execution_model"]["account_initial_cash"] = initial_cash
        result["execution_model"]["max_position_quantity"] = max_position_quantity
        metrics = result["metrics"]
        _record_backtest_run(
            "shared_intraday", code, "1m",
            {**metrics, "trades": metrics.get("closed_trades", 0)},
            strategy=f"{strategy_id}@{version}",
            detail={"data_range": result["data_range"], "bars": result["bars"],
                    "strategy_id": strategy_id, "strategy_version": version,
                    "execution_model": result["execution_model"]},
        )
        return result
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("统一策略历史回归失败")
        return err(f"统一策略历史回归失败：{exc}")


@bp.post("/api/backtest/macd-crossover")
def backtest_macd_crossover(body: dict = Body(...)):
    """5分钟MACD入场 + 30分钟趋势/分批退出对照实验。只读本地分钟线。"""
    try:
        code = str(body.get("code") or "").strip()
        e = code_error(code)
        if e:
            return err(e)
        period = str(body.get("period") or "5")
        if period != "5":
            return err("多周期卖飞归因实验固定使用5分钟执行Bar + 30分钟趋势Bar")
        start, end = body.get("start"), body.get("end")
        start_at = pd.Timestamp(start) if start else None
        end_at = pd.Timestamp(end) if end else None
        if end_at is not None and len(str(end).strip()) == 10:
            end_at += pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        if start_at is not None and end_at is not None and start_at > end_at:
            return err("回测开始日期不能晚于结束日期")
        before = str(end_at) if end_at is not None else None
        primary = store.load_minute_page(
            "bond", code, "5", before=before, limit=5000, inclusive=end_at is not None
        )
        if primary is None or primary.empty:
            return err("本地没有该转债5分钟线，请先同步5分钟行情")
        if end_at is not None:
            primary = primary[pd.to_datetime(primary["datetime"]) <= end_at]
        from stock_analysis.macd_exit_comparison import _complete_higher_bars, run_exit_comparison
        # 30分钟Bar由同一批本地5分钟Bar按交易时段边界重采样，保证周期数据一致。
        # 重采样器会保留盘中未完成Bar；回测必须剔除不足6根5分钟Bar的30分钟组。
        higher = resample_minute_from5(primary, 30)
        higher = _complete_higher_bars(primary, higher, base_bars=6)
        evaluation_bars = int((pd.to_datetime(primary["datetime"]) >= start_at).sum()) if start_at is not None else len(primary)
        if evaluation_bars < 40:
            return err(f"回测区间5分钟有效K线不足40根：{evaluation_bars}")
        profile = store.connect().execute(
            "SELECT name FROM bond_profile WHERE code=?", (code,)
        ).fetchone()
        result = run_exit_comparison(
            primary, higher, code=code, name=profile[0] if profile else "",
            initial_cash=float(body.get("initial_cash", 100000)),
            position_pct=float(body.get("position_pct", 100)),
            start_at=str(start_at) if start_at is not None else None,
        )
        result["data_source"] = "local_minute_bar"
        result["volume_quality"] = {
            "5m_trusted_ratio": float(primary["volume_source"].notna().mean()) if "volume_source" in primary.columns else 0.0,
            "30m_trusted_ratio": float(primary["volume_source"].notna().mean()) if "volume_source" in primary.columns else 0.0,
        }
        return result
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("多周期MACD卖飞归因回测失败")
        return err(f"多周期MACD卖飞归因回测失败：{exc}")


@bp.post("/api/strategy/combinations/{combination_id}/versions/with-part")
def create_combination_version_with_part(combination_id: str, body: dict = Body(...)):
    """原子创建买入/卖出/风控策略版本，并创建绑定该版本的新组合版本。"""
    from stock_analysis import strategy_repository
    from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
    try:
        part = str(body.get("part") or "").strip()
        kinds = {"buy": StrategyKind.BUY, "sell": StrategyKind.SELL, "risk": StrategyKind.RISK}
        if part not in kinds:
            return err("part仅支持buy/sell/risk")
        asset = body.get("strategy") or {}
        if not isinstance(asset, dict):
            return err("strategy必须是对象")
        strategy_id = str(asset.get("strategy_id") or "").strip()
        name = str(asset.get("name") or "").strip()
        definition = asset.get("definition") or {}
        parameters = asset.get("parameters") or {}
        if not strategy_id or not name or len(name) > 80:
            return err("策略ID和名称不能为空，名称不能超过80个字符")
        if not isinstance(definition, dict) or not isinstance(parameters, dict):
            return err("策略definition和parameters必须是对象")
        if part in ("buy", "sell"):
            from stock_analysis.strategy_set_rules import RuleParams
            rule_snapshot = definition.get("legacy_rules_snapshot")
            required_field = "entry_rules" if part == "buy" else "exit_rules"
            if not isinstance(rule_snapshot, dict) or not isinstance(definition.get(required_field), dict) or not definition[required_field]:
                return err(f"{part}策略必须包含{required_field}和完整legacy_rules_snapshot")
            RuleParams.from_dict(rule_snapshot).validate()
        else:
            from stock_analysis.strategy_set_presets import AccountParams
            risk_account = definition.get("account") or {}
            risk_rules = definition.get("risk_rules") or {}
            if not isinstance(risk_account, dict) or not isinstance(risk_rules, dict):
                return err("风控策略account和risk_rules必须是对象")
            AccountParams(**risk_account)
            try:
                max_trade_risk = float(risk_rules["max_trade_risk_ratio"])
                if not 0 < max_trade_risk <= 0.02:
                    return err("风控策略单笔风险必须大于0且不超过2%")
            except (KeyError, TypeError, ValueError):
                return err("风控策略缺少有效max_trade_risk_ratio")
        expected_parent = int(asset.get("expected_parent_version") or 0)
        version = StrategyVersion(
            strategy_id=strategy_id, version=expected_parent + 1, kind=kinds[part],
            lifecycle=StrategyLifecycle.DRAFT, definition=definition,
            parameters=parameters, parent_version=expected_parent or None,
        )
        saved = strategy_repository.create_strategy_part_and_combination_version_atomic(
            strategy_version=version, part=part, strategy_name=name,
            strategy_description=str(asset.get("description") or ""),
            combination_id=combination_id,
            combination_name=str(body.get("name") or "").strip(),
            combination_description=str(body.get("description") or ""),
            refs=body.get("refs") or {}, account=body.get("account") or {},
            execution=body.get("execution") or {},
            expected_strategy_parent=expected_parent,
            expected_combination_parent=int(body.get("parent_version") or 0),
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "更新组合策略"),
        )
        return {"ok": True, "strategy": saved["strategy"], "combination": saved["combination"],
                "transactional": True}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("原子保存策略资产与组合版本失败")
        return err("原子保存策略资产与组合版本失败，事务已回滚", 500)


@bp.post("/api/strategy/combinations/{combination_id}/versions/with-selection")
def create_combination_version_with_selection(combination_id: str, body: dict = Body(...)):
    """原子创建选债策略版本并将其绑定到新的组合版本；任一步失败均整体回滚。"""
    from stock_analysis import strategy_repository
    from stock_analysis.strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        selection = body.get("selection") or {}
        if not isinstance(selection, dict):
            return err("selection必须是对象")
        strategy_id = str(selection.get("strategy_id") or "").strip()
        name = str(selection.get("name") or "").strip()
        definition = selection.get("definition") or {}
        parameters = selection.get("parameters") or {}
        if not strategy_id or not name or len(name) > 80:
            return err("选债策略ID和名称不能为空，名称不能超过80个字符")
        if not isinstance(definition, dict) or not isinstance(parameters, dict):
            return err("选债策略definition和parameters必须是对象")
        expected_selection_parent = int(selection.get("expected_parent_version") or 0)
        selection_version = StrategyVersion(
            strategy_id=strategy_id, version=expected_selection_parent + 1,
            kind=StrategyKind.SELECTION, lifecycle=StrategyLifecycle.DRAFT,
            definition=definition, parameters=parameters,
            parent_version=expected_selection_parent or None,
        )
        saved = strategy_repository.create_selection_and_combination_version_atomic(
            selection_version=selection_version, selection_name=name,
            selection_description=str(selection.get("description") or ""),
            combination_id=combination_id,
            combination_name=str(body.get("name") or "").strip(),
            combination_description=str(body.get("description") or ""),
            refs=body.get("refs") or {}, account=body.get("account") or {},
            execution=body.get("execution") or {},
            expected_selection_parent=expected_selection_parent,
            expected_combination_parent=int(body.get("parent_version") or 0),
            actor=str(body.get("actor") or "operator"),
            reason=str(body.get("reason") or "更新组合选债策略"),
        )
        return {"ok": True, "selection": saved["selection"], "combination": saved["combination"],
                "transactional": True}
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("原子保存选债策略与组合版本失败")
        return err("原子保存选债策略与组合版本失败，事务已回滚", 500)

