"""Application use case for the single-bond backtest endpoint."""
from __future__ import annotations

from application.services.backtest_parameters import with_parameter_overrides
from typing import Any, Callable

import pandas as pd


class SingleBondBacktestError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class SingleBondBacktestService:
    """Owns validation, market-data orchestration, execution and response assembly."""

    def __init__(
        self, *, validate_code: Callable, supported_periods: Any,
        daily_params: Any, minute_params: Any, bars_per_year: dict,
        cost: Any, fetch_bond_daily: Callable, fetch_bond_kline: Callable,
        fetch_index_kline: Callable, fetch_index_daily: Callable,
        build_signals: Callable, run_backtest: Callable,
        indicator_macd: Callable, indicator_kdj: Callable, indicator_rsi: Callable,
        signal_params: Callable, record_history: Callable, logger: Any,
    ):
        self.validate_code = validate_code
        self.supported_periods = supported_periods
        self.daily_params, self.minute_params = daily_params, minute_params
        self.bars_per_year, self.cost = bars_per_year, cost
        self.fetch_bond_daily, self.fetch_bond_kline = fetch_bond_daily, fetch_bond_kline
        self.fetch_index_kline, self.fetch_index_daily = fetch_index_kline, fetch_index_daily
        self.build_signals, self.run_backtest = build_signals, run_backtest
        self.indicator_macd, self.indicator_kdj, self.indicator_rsi = indicator_macd, indicator_kdj, indicator_rsi
        self.signal_params, self.record_history, self.logger = signal_params, record_history, logger

    def run(self, body: dict) -> dict:
        try:
            return self._run(body or {})
        except SingleBondBacktestError:
            raise
        except ValueError as exc:
            raise SingleBondBacktestError(f"回测参数不合法：{exc}") from exc
        except Exception as exc:
            self.logger.exception("单标的回测失败")
            raise SingleBondBacktestError(
                "回测执行失败，请检查代码与周期后重试；详情见服务端日志", 500,
            ) from exc

    def _run(self, body: dict) -> dict:
        code = str(body.get("code", "")).strip()
        error = self.validate_code(code)
        if error:
            raise SingleBondBacktestError(error)
        period = body.get("period", "15")
        if period not in self.supported_periods:
            raise SingleBondBacktestError(f"不支持的周期 {period}")
        base = self.daily_params if period in ("daily", "weekly") else self.minute_params
        stop_loss = float(body.get("stop_loss", base.stop_loss))
        if 1 <= stop_loss <= 50:
            stop_loss /= 100.0
        take_profit = float(body.get("take_profit", 0))
        if 1 < take_profit <= 100:
            take_profit /= 100.0
        vol_mult = float(body.get("vol_mult", base.vol_mult))
        breakout_window = int(body.get("breakout_window", base.breakout_window))
        if not 0 < stop_loss <= 0.5:
            raise SingleBondBacktestError("止损比例需在 0~50% 之间")
        if not 0 <= take_profit <= 1:
            raise SingleBondBacktestError("止盈比例需在 0~100% 之间")
        if not 0 < vol_mult <= 10 or not 2 <= breakout_window <= 250:
            raise SingleBondBacktestError("成交量倍数或突破窗口参数超出有效范围")
        params = with_parameter_overrides(
            base, stop_loss=stop_loss, take_profit=take_profit,
            vol_mult=vol_mult, breakout_window=breakout_window,
        )
        market_mode = body.get("market_mode", "any")
        entry_mode = body.get("entry_mode", "breakout")
        if market_mode not in ("any", "both", "off") or entry_mode not in ("breakout", "turn"):
            raise SingleBondBacktestError("市场过滤或入场模式参数不合法")
        cash = float(body.get("cash", 100000))
        if not 1000 <= cash <= 100_000_000:
            raise SingleBondBacktestError("回测资金需在 1000~1亿元之间")
        if period == "daily":
            frame, bars_per_year, index_minute = self.fetch_bond_daily(code), 252, None
        else:
            frame = self.fetch_bond_kline(code, period)
            bars_per_year = 52 if period == "weekly" else self.bars_per_year[period]
            index_minute = self.fetch_index_kline("000001", period)
        if frame is None or len(frame) < 60:
            count = 0 if frame is None else len(frame)
            raise SingleBondBacktestError(f"数据不足（{count}根），该接口分钟历史较浅，建议用日线回测")
        sh = self.fetch_index_daily("000001")
        cyb = self.fetch_index_daily("399006")
        signals = self.build_signals(frame, params, sh, cyb, market_mode, index_min_df=index_minute)
        if entry_mode == "turn":
            signals["entry"] = signals["turn_up"].fillna(False)
        result = self.run_backtest(
            signals, code, params, cost=self.cost, initial_cash=cash,
            bars_per_year=bars_per_year,
        )
        step = max(1, len(result.equity) // 500)
        equity = result.equity.iloc[::step]
        time_column = "datetime" if "datetime" in frame.columns else "date"
        trades = result.trades.copy()
        for column in ("entry_time", "exit_time"):
            if column in trades.columns:
                trades[column] = trades[column].astype(str)
        macd = self.indicator_macd(frame["close"])
        kdj = self.indicator_kdj(frame)
        rsi = self.indicator_rsi(frame["close"], self.signal_params(period).rsi_period)
        closes = frame["close"].reset_index(drop=True)
        ma5 = closes.rolling(5, min_periods=1).mean().round(4)
        ma20 = closes.rolling(20, min_periods=1).mean().round(4)
        times = (frame[time_column].dt.strftime("%m-%d %H:%M").tolist()
                 if "datetime" in frame.columns
                 else frame["date"].dt.strftime("%Y-%m-%d").tolist())
        time_index = {value: index for index, value in enumerate(times)}

        def normalize_time(value: Any) -> str:
            timestamp = pd.to_datetime(value, errors="coerce")
            if pd.isna(timestamp):
                raw = str(value)
                return raw[:16] if len(raw) > 16 else raw
            return timestamp.strftime("%m-%d %H:%M") if "datetime" in frame.columns else timestamp.strftime("%Y-%m-%d")

        marks = []
        for trade in trades.to_dict("records"):
            buy_index = time_index.get(normalize_time(trade["entry_time"]))
            sell_index = time_index.get(normalize_time(trade["exit_time"]))
            if buy_index is not None:
                marks.append({"i": buy_index, "kind": "buy", "price": trade["entry_price"], "ret": trade["ret"]})
            if sell_index is not None:
                marks.append({"i": sell_index, "kind": "sell", "price": trade["exit_price"], "ret": trade["ret"]})
        date_range = [str(frame[time_column].iloc[0]), str(frame[time_column].iloc[-1])]
        try:
            self.record_history("single", code, period, result.metrics,
                                strategy=f"entry:{entry_mode}",
                                detail={"range": date_range, "bars": len(frame)})
        except Exception:
            self.logger.exception("回测任务入库失败（不影响回测结果）")
        return {
            "metrics": result.metrics,
            "equity": {"times": equity.index.astype(str).tolist(), "values": equity.round(2).tolist()},
            "trades": trades.round(4).to_dict("records"),
            "data_range": date_range, "bars": len(frame),
            "kline": {"times": times, "ohlc": frame[["open", "close", "low", "high"]].values.tolist(),
                      "volume": frame["volume"].tolist()},
            "indicators": {
                "ma5": ma5.tolist(), "ma20": ma20.tolist(),
                "dif": macd["dif"].round(4).tolist(), "dea": macd["dea"].round(4).tolist(),
                "hist": macd["hist"].round(4).tolist(),
                "kdj_k": kdj["k"].round(2).tolist(), "kdj_d": kdj["d"].round(2).tolist(),
                "kdj_j": kdj["j"].round(2).tolist(),
                "rsi": [None if pd.isna(value) else round(float(value), 1) for value in rsi.tolist()],
            },
            "trade_marks": marks,
        }
