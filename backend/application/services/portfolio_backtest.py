"""Application use case for shared-cash multi-bond portfolio backtests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, Callable

import pandas as pd

from application.services.backtest_parameters import with_parameter_overrides


class PortfolioBacktestError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class PortfolioBacktestService:
    def __init__(
        self, *, supported_periods: Any, code_pattern: Any,
        daily_params: Any, minute_params: Any, bars_per_year: dict,
        fetch_bond_bars: Callable, fetch_index_daily: Callable,
        fetch_index_kline: Callable, run_portfolio: Callable,
        universe_queries: Any, logger: Any,
    ):
        self.supported_periods, self.code_pattern = supported_periods, code_pattern
        self.daily_params, self.minute_params = daily_params, minute_params
        self.bars_per_year = bars_per_year
        self.fetch_bond_bars, self.fetch_index_daily = fetch_bond_bars, fetch_index_daily
        self.fetch_index_kline, self.run_portfolio = fetch_index_kline, run_portfolio
        self.universe_queries, self.logger = universe_queries, logger

    def run(self, body: dict) -> dict:
        try:
            return self._run(body or {})
        except PortfolioBacktestError:
            raise
        except ValueError as exc:
            raise PortfolioBacktestError(f"回测参数不合法：{exc}") from exc
        except Exception as exc:
            self.logger.exception("组合回测失败")
            raise PortfolioBacktestError(
                "组合回测执行失败，请检查代码与周期后重试；详情见服务端日志", 500,
            ) from exc

    def _run(self, body: dict) -> dict:
        raw_codes = body.get("codes", "")
        if isinstance(raw_codes, (list, tuple)):
            codes = [str(code).strip() for code in raw_codes if str(code).strip()]
        else:
            codes = [code.strip() for code in str(raw_codes).replace("，", ",").split(",") if code.strip()]
        codes = list(dict.fromkeys(codes))
        period = body.get("period", "daily")
        if period not in self.supported_periods:
            raise PortfolioBacktestError(f"不支持的周期 {period}")
        base = self.daily_params if period in ("daily", "weekly") else self.minute_params
        stop_loss = float(body.get("stop_loss", base.stop_loss))
        if 1 <= stop_loss <= 50:
            stop_loss /= 100.0
        take_profit = float(body.get("take_profit", 0))
        if 1 < take_profit <= 100:
            take_profit /= 100.0
        vol_mult = float(body.get("vol_mult", base.vol_mult))
        breakout_window = int(body.get("breakout_window", base.breakout_window))
        if not 0 < stop_loss <= 0.5 or not 0 <= take_profit <= 1:
            raise PortfolioBacktestError("止损需在 0~50%、止盈需在 0~100% 之间")
        if not 0 < vol_mult <= 10 or not 2 <= breakout_window <= 250:
            raise PortfolioBacktestError("成交量倍数或突破窗口参数超出有效范围")
        params = replace_params(base, stop_loss, take_profit, vol_mult, breakout_window)
        market_mode = body.get("market_mode", "any")
        entry_mode = body.get("entry_mode", "breakout")
        if market_mode not in ("any", "both", "off") or entry_mode not in ("breakout", "turn"):
            raise PortfolioBacktestError("市场过滤或入场模式参数不合法")
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            raise PortfolioBacktestError("回测资金需在 1000~1亿元之间")
        start_date = str(body.get("start_date") or "").strip() or None
        end_date = str(body.get("end_date") or "").strip() or None
        try:
            start_bound = date.fromisoformat(start_date) if start_date else None
            end_bound = date.fromisoformat(end_date) if end_date else None
        except ValueError as exc:
            raise PortfolioBacktestError("回测区间日期必须使用 YYYY-MM-DD") from exc
        if start_bound and end_bound and end_bound < start_bound:
            raise PortfolioBacktestError("回测结束日期不能早于开始日期")
        membership = None
        pool_id = str(body.get("pool_id") or "").strip()
        if pool_id:
            pool = self.universe_queries.get_pool(pool_id)
            if pool is None:
                raise PortfolioBacktestError("指定的回测标的池不存在")
            if pool["pool_type"] == "dynamic":
                if period != "daily":
                    raise PortfolioBacktestError("动态标的池首期仅支持日线回测，周线/分钟线暂不支持")
                if not start_date or not end_date:
                    raise PortfolioBacktestError("动态标的池回测必须明确开始和结束日期")
                snapshots = self.universe_queries.list_pool_snapshots(pool_id, start_date, end_date)
                snapshot_map = {row["snapshot_date"]: set(row["codes"]) for row in snapshots}
                trading_dates = self.universe_queries.trading_dates(start_date, end_date)
                missing = [day for day in trading_dates if day not in snapshot_map]
                if not trading_dates:
                    raise PortfolioBacktestError("指定区间没有本地可转债日线交易日期")
                if missing:
                    raise PortfolioBacktestError(
                        f"动态池缺少 {len(missing)} 个交易日收盘快照（{', '.join(missing[:5])}）；"
                        "禁止沿用旧成员或当前成员回填历史"
                    )
                membership = snapshot_map
                codes = sorted(set().union(*snapshot_map.values())) if snapshot_map else []
                if len(codes) < 2:
                    raise PortfolioBacktestError("该动态池区间内有效成员不足2只")
            else:
                as_of = start_date or self.universe_queries.last_trading_day().isoformat()
                snapshot = self.universe_queries.get_pool(pool_id, as_of)
                if not snapshot or not snapshot.get("snapshot_available"):
                    raise PortfolioBacktestError(
                        f"静态标的池在 {as_of} 之前没有可用成员快照，不能回填当前成员"
                    )
                codes = list(snapshot.get("codes") or [])
        max_codes = 1000 if period in ("daily", "weekly") else 20
        if not 2 <= len(codes) <= max_codes:
            limit = "2~1000" if max_codes == 1000 else "2~20"
            raise PortfolioBacktestError(f"{period} 周期组合回测需选择 {limit} 个转债")
        bad = [code for code in codes if not self.code_pattern.match(code)]
        if bad:
            raise PortfolioBacktestError(f"代码必须是6位数字：{'、'.join(bad)}")

        def load_bond(code):
            try:
                frame = self.fetch_bond_bars(code, period)
                if frame is None or len(frame) < 60:
                    return code, None, "有效历史不足60根"
                if start_bound or end_bound:
                    dates = pd.to_datetime(frame["date"]).dt.date
                    if start_bound:
                        warmup_days = 2200 if period == "weekly" else (600 if period == "daily" else 45)
                        frame = frame.loc[dates >= start_bound - timedelta(days=warmup_days)].copy()
                    if end_bound:
                        frame = frame.loc[pd.to_datetime(frame["date"]).dt.date <= end_bound].copy()
                if len(frame) < 60:
                    return code, None, "所选区间及指标预热历史不足60根"
                return code, frame.reset_index(drop=True), None
            except Exception as exc:
                return code, None, f"{type(exc).__name__}: {str(exc)[:160]}"

        with ThreadPoolExecutor(max_workers=min(8, len(codes)), thread_name_prefix="portfolio-data") as executor:
            loaded = list(executor.map(load_bond, codes))
        frames, skipped, skipped_details = {}, [], []
        for code, frame, reason in loaded:
            if frame is None:
                skipped.append(code)
                skipped_details.append({"code": code, "reason": reason})
            else:
                frames[code] = frame
        if len(frames) < 2:
            raise PortfolioBacktestError(f"有效数据不足2只（跳过：{','.join(skipped)}）")
        total_bars = sum(len(frame) for frame in frames.values())
        max_total = 1_200_000 if period in ("daily", "weekly") else 300_000
        if total_bars > max_total:
            raise PortfolioBacktestError(
                f"本次数据规模为 {total_bars:,} 根，超过 {max_total:,} 根安全上限；"
                "请缩小标的池或使用日线周期，避免回测占用过多内存"
            )
        sh, cyb = self.fetch_index_daily("000001"), self.fetch_index_daily("399006")
        bars_per_year = 52 if period == "weekly" else (252 if period == "daily" else self.bars_per_year[period])
        index_minute = None
        if period != "daily":
            try:
                index_minute = self.fetch_index_kline("000001", period)
            except Exception as exc:
                self.logger.warning("组合回测：大盘 %s 线获取失败，拐点过滤将降级：%s", period, exc)
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.20))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1 <= max_positions <= 20:
            raise PortfolioBacktestError("最大持仓数需在1~20之间")
        if not 0.01 <= max_position_pct <= 1:
            raise PortfolioBacktestError("单券仓位上限需在1%~100%之间")
        if not 0.1 <= max_total_exposure <= 1:
            raise PortfolioBacktestError("组合总仓位上限需在10%~100%之间")
        output = self.run_portfolio(
            frames, params, market_mode, cash, sh, cyb, bars_per_year,
            index_min_df=index_minute, entry_mode=entry_mode,
            max_positions=max_positions, max_position_pct=max_position_pct,
            max_total_exposure=max_total_exposure, start_date=start_date,
            end_date=end_date, universe_membership=membership,
        )
        for trade in output["trades"]:
            for column in ("entry_time", "exit_time"):
                trade[column] = str(trade[column])
        output.update({
            "skipped": skipped, "skipped_details": skipped_details,
            "requested_codes": len(codes), "loaded_codes": len(frames),
            "total_bars": total_bars,
        })
        if pool_id:
            output["universe_pool_id"] = pool_id
        return output


def replace_params(base, stop_loss, take_profit, vol_mult, breakout_window):
    """Compatibility wrapper retained for callers of the original helper."""
    return with_parameter_overrides(
        base,
        stop_loss=stop_loss,
        take_profit=take_profit,
        vol_mult=vol_mult,
        breakout_window=breakout_window,
    )
