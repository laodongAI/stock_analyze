# -*- coding: utf-8 -*-
"""自选转债策略回测 API：逐券日收益与等权组合日收益。"""
from datetime import date
from fastapi import APIRouter, Body

from server.helpers import code_error
from server.responses import err
from stock_analysis.bonds import fetch_bond_kline, fetch_index_daily
from stock_analysis import oversold_rebound
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.favorites_backtest")


@bp.post("/api/backtest/favorites/daily")
def favorites_daily_backtest(body: dict = Body(default={})):
    """对自选券逐只执行15分钟超跌反弹回测，输出逐日盯市收益和等权组合收益。"""
    if not isinstance(body, dict):
        return err("请求体必须是对象")
    try:
        raw = body.get("codes", [])
        if isinstance(raw, str):
            codes = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        elif isinstance(raw, (list, tuple)):
            codes = [str(x).strip() for x in raw if str(x).strip()]
        else:
            return err("codes必须是数组或逗号分隔字符串")
        codes = list(dict.fromkeys(codes))
        if not 1 <= len(codes) <= 30:
            return err("自选股回测支持1~30只转债")
        for code in codes:
            message = code_error(code)
            if message:
                return err(message)
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            return err("单券回测资金需在1000~1亿元之间")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return err("params必须是对象")
        start_raw, end_raw = str(body.get("start_date") or "").strip(), str(body.get("end_date") or "").strip()
        try:
            start = date.fromisoformat(start_raw) if start_raw else None
            end = date.fromisoformat(end_raw) if end_raw else None
        except ValueError:
            return err("回测区间日期必须使用YYYY-MM-DD")
        if start and end and end < start:
            return err("回测结束日期不能早于开始日期")

        index_daily = fetch_index_daily("000001")
        if index_daily is None or index_daily.empty:
            return err("指数日线不可用，市场环境过滤失败关闭，本次不执行回测")
        results, skipped = [], []
        for code in codes:
            try:
                bars = fetch_bond_kline(code, "15")
                if bars is None or len(bars) < 100:
                    skipped.append({"code": code, "reason": "15分钟历史不足100根"})
                    continue
                item = oversold_rebound.run_oversold_rebound_backtest(
                    bars, index_daily, code, cash=cash, params=params)
                curve = [
                    row for row in item.get("daily_curve", [])
                    if (not start or date.fromisoformat(row["date"]) >= start)
                    and (not end or date.fromisoformat(row["date"]) <= end)
                ]
                range_equity, range_peak, range_drawdown = cash, cash, 0.0
                for daily in curve:
                    range_equity *= 1 + float(daily["daily_return"])
                    range_peak = max(range_peak, range_equity)
                    range_drawdown = min(range_drawdown, range_equity / range_peak - 1)
                range_metrics = dict(item["metrics"])
                range_metrics.update({
                    "period_total_return": range_equity / cash - 1,
                    "period_max_drawdown": range_drawdown,
                    "period_final_equity": round(range_equity, 2),
                })
                results.append({
                    "code": code, "metrics": range_metrics, "daily_curve": curve,
                    "trades": item["trades"], "signal_count": item["signal_count"],
                    "bars": item["bars"], "risk": item["risk"],
                    "data_range": ([curve[0]["date"], curve[-1]["date"]] if curve else item["data_range"]),
                })
            except (TypeError, ValueError) as exc:
                skipped.append({"code": code, "reason": str(exc)})
            except Exception as exc:
                log.warning("自选股回测单券失败 code=%s: %s", code, exc)
                skipped.append({"code": code, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"})
        if not results:
            return err("自选股均无可用回测结果：" + "；".join(
                f"{x['code']} {x['reason']}" for x in skipped[:8]))

        # 区间起点等额初始化独立子账户：每只券初始分配cash，不做每日再平衡。
        # 用单券逐日收益率更新各自权益，避免直接平均收益率产生隐含每日再平衡。
        day_map = {}
        for item in results:
            for row in item["daily_curve"]:
                day_map.setdefault(row["date"], {})[item["code"]] = float(row["daily_return"])
        initial_equity = cash * len(results)
        sub_equity = {item["code"]: cash for item in results}
        daily_rows, equity = [], initial_equity
        for day in sorted(day_map):
            previous_equity = equity
            for item in results:
                code = item["code"]
                sub_equity[code] *= 1 + day_map[day].get(code, 0.0)
            equity = sum(sub_equity.values())
            daily_pnl = equity - previous_equity
            daily_return = daily_pnl / previous_equity if previous_equity > 0 else 0.0
            daily_rows.append({
                "date": day, "daily_return": round(daily_return, 8),
                "daily_pnl": round(daily_pnl, 2),
                "equity": round(equity, 2),
                "by_code": {code: round(value, 8) for code, value in day_map[day].items()},
            })
        avg_return = sum(float(x["metrics"].get("period_total_return", 0)) for x in results) / len(results)
        return {
            "strategy": "oversold_rebound_v1", "timeframe": "15m",
            "execution": "15分钟收盘确认，下一根可执行Bar开盘成交；日末权益盯市",
            "portfolio_method": "区间起点等额初始化独立子账户；不做每日再平衡；无Bar/无持仓子账户当日收益按0计",
            "cash_per_bond": cash, "requested_codes": codes,
            "loaded_codes": [x["code"] for x in results], "skipped": skipped,
            "results": results, "daily_rows": daily_rows,
            "summary": {
                "requested": len(codes), "loaded": len(results), "skipped": len(skipped),
                "average_single_return": round(avg_return, 8),
                "portfolio_initial_equity": round(initial_equity, 2),
                "portfolio_total_return": round(equity / initial_equity - 1, 8),
                "portfolio_final_equity": round(equity, 2),
                "positive_days": sum(1 for x in daily_rows if x["daily_return"] > 0),
                "negative_days": sum(1 for x in daily_rows if x["daily_return"] < 0),
            },
            "risk_note": "历史模拟不代表未来收益；单券独立等额不等同于共享现金组合成交。",
        }
    except (TypeError, ValueError) as exc:
        return err(f"自选股回测参数不合法：{exc}")
    except Exception:
        log.exception("自选股超跌反弹策略回测失败")
        return err("自选股回测失败，请查看服务端日志", 500)
