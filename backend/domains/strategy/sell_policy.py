# -*- coding: utf-8 -*-
"""Versioned MACD/KDJ sell-exit policy contract.

This module validates strategy intent only. It does not place orders or mutate a paper
ledger; runtime execution remains blocked until the combination-specific Session exists.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from domains.market.indicators import macd as calculate_macd


@dataclass(frozen=True)
class MacdSellPolicy:
    policy_type: str = "macd_staged_trend"
    execution_timeframe: str = "5m"
    trend_timeframe: str = "30m"
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    first_exit_on_dead_cross: str = "half"
    first_exit_ratio: float = 0.5
    remaining_exit_confirmation: str = "higher_tf_dead_cross"
    kdj_overbought_j: float = 80.0
    use_kdj_confirmation: bool = False
    stop_loss_pct: float = 2.0
    profit_protection: str = "break_even_after_first_exit"
    trailing_drawdown_pct: float = 1.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MacdSellPolicy":
        data = dict(data or {})
        allowed = set(cls.__dataclass_fields__)
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise ValueError(f"未知MACD卖出策略参数：{unknown}")
        obj = cls(**data)
        obj.validate()
        return obj

    def validate(self) -> None:
        if self.policy_type != "macd_staged_trend":
            raise ValueError("当前仅支持macd_staged_trend卖出策略")
        if self.execution_timeframe != "5m" or self.trend_timeframe != "30m":
            raise ValueError("当前策略固定使用5分钟执行周期和30分钟趋势周期")
        if not (2 <= self.macd_fast < self.macd_slow <= 100):
            raise ValueError("MACD参数必须满足2<=fast<slow<=100")
        if not (2 <= self.macd_signal <= 50):
            raise ValueError("MACD signal必须在2到50之间")
        if self.first_exit_on_dead_cross not in ("half", "all"):
            raise ValueError("首次MACD死叉退出方式只能是half或all")
        if not 0 < float(self.first_exit_ratio) <= 1:
            raise ValueError("首次退出比例必须在(0,1]之间")
        if self.first_exit_on_dead_cross == "all" and float(self.first_exit_ratio) != 1:
            raise ValueError("全部退出时first_exit_ratio必须为1")
        if self.remaining_exit_confirmation not in (
            "higher_tf_dead_cross", "higher_tf_hist_weakening", "either"
        ):
            raise ValueError("不支持的高周期退出确认方式")
        if not 0 <= float(self.kdj_overbought_j) <= 150:
            raise ValueError("KDJ J阈值必须在0到150之间")
        if not 0 < float(self.stop_loss_pct) <= 2.0:
            raise ValueError("单笔止损上限必须大于0且不超过2%")
        if self.profit_protection not in (
            "none", "break_even_after_first_exit", "trailing_after_first_exit"
        ):
            raise ValueError("不支持的利润保护方式")
        if not 0 < float(self.trailing_drawdown_pct) <= 5:
            raise ValueError("移动止盈回撤比例必须在(0,5]之间")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)


def compile_sell_policy(definition: dict[str, Any]) -> MacdSellPolicy:
    """Compile the immutable sell strategy definition into a validated exit policy."""
    if not isinstance(definition, dict):
        raise ValueError("卖出策略定义必须是对象")
    raw = definition.get("macd_exit_policy")
    if not isinstance(raw, dict):
        raise ValueError("卖出策略版本缺少macd_exit_policy")
    return MacdSellPolicy.from_dict(raw)



def _macd(values):
    """Compatibility-shaped view over the canonical market MACD calculation."""
    import pandas as pd

    result = calculate_macd(
        pd.Series(values, dtype="float64"),
        fast_min_periods=12,
        slow_min_periods=26,
        signal_min_periods=9,
    )
    return result["dif"], result["dea"], result["hist"]


def macd_exit_snapshot(frame, index: int, *, trend_minutes: int = 30) -> dict[str, Any]:
    """Build a no-lookahead MACD/KDJ snapshot using only bars up to index."""
    import pandas as pd

    if frame is None or index < 1 or index >= len(frame):
        return {"ready": False, "reason": "指标历史数据不足"}
    part = frame.iloc[: index + 1].copy()
    required = {"dt", "high", "low", "close"}
    if not required.issubset(part.columns):
        return {"ready": False, "reason": "缺少MACD/KDJ计算所需OHLC字段"}
    part["dt"] = pd.to_datetime(part["dt"])
    part = part.sort_values("dt").drop_duplicates("dt", keep="last")
    close = part["close"].astype(float)
    dif5, dea5, hist5 = _macd(close)
    if len(part) < 36 or pd.isna(dif5.iloc[-2]) or pd.isna(dea5.iloc[-1]):
        return {"ready": False, "reason": "5分钟MACD历史数据不足"}
    low9 = part["low"].astype(float).rolling(9, min_periods=9).min()
    high9 = part["high"].astype(float).rolling(9, min_periods=9).max()
    span = (high9 - low9).replace(0, float("nan"))
    rsv = ((close - low9) / span * 100).fillna(50)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d

    now = pd.Timestamp(part["dt"].iloc[-1])
    closed_end = now.floor(f"{trend_minutes}min")
    trend_source = part.loc[part["dt"] <= closed_end].set_index("dt")
    trend_close = trend_source["close"].resample(
        f"{trend_minutes}min", label="right", closed="right"
    ).last().dropna()
    dif30, dea30, hist30 = _macd(trend_close)
    trend_ready = len(trend_close) >= 36 and len(dif30) >= 2 and pd.notna(dif30.iloc[-1]) and pd.notna(dea30.iloc[-1])
    return {
        "ready": True, "at": now.isoformat(),
        "dif5": float(dif5.iloc[-1]), "dea5": float(dea5.iloc[-1]),
        "prev_dif5": float(dif5.iloc[-2]), "prev_dea5": float(dea5.iloc[-2]),
        "hist5": float(hist5.iloc[-1]), "j": float(j.iloc[-1]),
        "trend_ready": bool(trend_ready),
        "dif30": float(dif30.iloc[-1]) if trend_ready else None,
        "dea30": float(dea30.iloc[-1]) if trend_ready else None,
        "prev_dif30": float(dif30.iloc[-2]) if trend_ready else None,
        "prev_dea30": float(dea30.iloc[-2]) if trend_ready else None,
        "hist30": float(hist30.iloc[-1]) if trend_ready else None,
        "prev_hist30": float(hist30.iloc[-2]) if trend_ready else None,
    }


def evaluate_macd_exit(policy: MacdSellPolicy, snapshot: dict[str, Any],
                       state: dict[str, Any], *, avg_entry_price: float,
                       close: float, peak_close: float) -> dict[str, Any]:
    """Pure staged-exit state machine. State advances only after an actual fill."""
    policy.validate()
    current = dict(state or {})
    if not snapshot.get("ready"):
        return {"action": "hold", "state": current, "reason": snapshot.get("reason", "指标未就绪")}
    # Keep the exit signal armed while DIF remains below DEA. If an order expires
    # without filling, the next decision slot can safely submit it again.
    first_cross = snapshot["dif5"] < snapshot["dea5"]
    trend_dead_cross = bool(
        snapshot.get("trend_ready")
        and snapshot["prev_dif30"] >= snapshot["prev_dea30"]
        and snapshot["dif30"] < snapshot["dea30"]
    )
    trend_hist_weak = bool(
        snapshot.get("trend_ready")
        and snapshot["hist30"] < snapshot["prev_hist30"]
        and snapshot["hist30"] < 0
    )
    if current.get("first_exit_done"):
        if policy.profit_protection == "break_even_after_first_exit" and close <= avg_entry_price:
            return {"action": "exit_all", "stage": "break_even_protection",
                    "reason": "首次减仓后跌回持仓均价，触发回本保护", "state": current}
        peak = max(float(current.get("peak_after_first_exit") or 0), float(peak_close))
        current["peak_after_first_exit"] = peak
        if (policy.profit_protection == "trailing_after_first_exit" and peak > 0
                and close <= peak * (1 - policy.trailing_drawdown_pct / 100)):
            return {"action": "exit_all", "stage": "trailing_protection",
                    "reason": f"首次减仓后从峰值回撤达到{policy.trailing_drawdown_pct:.2f}%",
                    "state": current}
        confirmed = {
            "higher_tf_dead_cross": trend_dead_cross,
            "higher_tf_hist_weakening": trend_hist_weak,
            "either": trend_dead_cross or trend_hist_weak,
        }[policy.remaining_exit_confirmation]
        if confirmed:
            return {"action": "exit_all", "stage": "trend_confirmed",
                    "reason": "30分钟趋势确认走弱，退出剩余仓位", "state": current,
                    "indicators": snapshot}
        return {"action": "hold", "state": current, "indicators": snapshot}

    kdj_ok = (not policy.use_kdj_confirmation) or snapshot["j"] >= policy.kdj_overbought_j
    if first_cross and kdj_ok:
        if policy.first_exit_on_dead_cross == "all" or policy.first_exit_ratio >= 1:
            return {"action": "exit_all", "stage": "first_exit_all",
                    "reason": "5分钟MACD死叉，按策略全部退出", "state": current,
                    "indicators": snapshot}
        return {"action": "exit_partial", "stage": "first_partial",
                "fraction": policy.first_exit_ratio,
                "reason": "5分钟MACD死叉，首次按设定比例减仓；剩余仓位等待30分钟趋势确认",
                "state": current, "indicators": snapshot}
    return {"action": "hold", "state": current, "indicators": snapshot}
