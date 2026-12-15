"""Application query use case for the convertible-bond detail chart payload."""
from __future__ import annotations

from typing import Any, Callable


class BondDetailNotFoundError(LookupError):
    """Requested bond history has no available bars."""


class BondDetailQueryService:
    def __init__(
        self,
        *,
        fetch_bond_kline: Callable,
        fetch_stock_spot: Callable,
        bond_stock_mapping: Callable,
        fetch_stock_kline: Callable,
        daily_params: Any,
        minute_params: Any,
        build_signals: Callable,
        macd: Callable,
        kdj: Callable,
        index_states: Callable,
        cache_age: Callable,
        logger: Any,
    ) -> None:
        self._fetch_bond_kline = fetch_bond_kline
        self._fetch_stock_spot = fetch_stock_spot
        self._bond_stock_mapping = bond_stock_mapping
        self._fetch_stock_kline = fetch_stock_kline
        self._daily_params = daily_params
        self._minute_params = minute_params
        self._build_signals = build_signals
        self._macd = macd
        self._kdj = kdj
        self._index_states = index_states
        self._cache_age = cache_age
        self._logger = logger

    def query(self, code: str, period: str) -> dict:
        if period not in ("1", "5", "15", "30", "60", "daily", "weekly"):
            raise ValueError(f"不支持的周期 {period}")
        frame = self._fetch_bond_kline(code, period)
        if frame is None or frame.empty:
            raise BondDetailNotFoundError("无K线数据")

        is_daily = period in ("daily", "weekly")
        time_column = "date" if is_daily else "datetime"
        time_format = "%Y-%m-%d" if is_daily else "%m-%d %H:%M"
        params = self._daily_params if is_daily else self._minute_params
        signals = self._build_signals(frame, params)
        macd_values = self._macd(frame["close"])
        kdj_values = self._kdj(frame)
        marks = []
        for index, row in signals.iterrows():
            for condition, kind, label in (
                ("turn_up", "turn_up", "底部拐点"),
                ("turn_dn", "turn_dn", "高位拐点"),
                ("entry", "entry", "买入信号"),
                ("bottom", "bottom", "筑底"),
                ("stag_bull", "stag_bull", "滞跌背离"),
                ("stag_bear", "stag_bear", "滞涨预警"),
            ):
                if row[condition]:
                    marks.append({"i": int(index), "type": kind, "text": label})
                    break

        times = frame[time_column].dt.strftime(time_format).tolist()
        info = {"code": code, "name": "", "stock_code": None, "stock": None}
        try:
            mapping = self._bond_stock_mapping(code)
            info["name"] = mapping["bond_name"]
            info["stock_code"] = mapping["stock_code"]
            info["stock"] = self._fetch_stock_spot(mapping["stock_code"])
        except Exception as exc:
            self._logger.warning("转债 %s 正股映射/现价获取失败：%s", code, exc)

        stock_line = {}
        if info["stock_code"]:
            try:
                stock_frame = self._fetch_stock_kline(info["stock_code"], period)
                if stock_frame is not None and not stock_frame.empty:
                    base = stock_frame["close"].iloc[0]
                    stock_line = dict(zip(
                        stock_frame[time_column].dt.strftime(time_format),
                        ((stock_frame["close"] / base - 1) * 100).round(3),
                        strict=True,
                    ))
            except Exception as exc:
                self._logger.warning(
                    "转债 %s 正股 %s 同周期曲线获取失败：%s",
                    code, info["stock_code"], exc,
                )

        bond_base = frame["close"].iloc[0]
        cache_key = (
            f"bond_rs_{code}_{period}" if period in ("15", "30", "60")
            else f"bond_kl_{code}_weekly" if period == "weekly"
            else f"bond_min_{code}_{period}"
        )
        return {
            "info": info,
            "period": period,
            "times": times,
            "ohlc": frame[["open", "close", "low", "high"]].values.tolist(),
            "volume": frame["volume"].tolist(),
            "bond_pct": ((frame["close"] / bond_base - 1) * 100).round(3).tolist(),
            "macd": {column: macd_values[column].round(4).tolist() for column in ("dif", "dea", "hist")},
            "kdj": {column: kdj_values[column].round(2).tolist() for column in ("k", "d", "j")},
            "marks": marks,
            "stock_line": stock_line,
            "market": self._index_states(period),
            "data_range": [times[0], times[-1]],
            "bars": len(frame),
            "stale_seconds": self._cache_age(cache_key),
        }


__all__ = ["BondDetailQueryService", "BondDetailNotFoundError"]
