# -*- coding: utf-8 -*-
"""Versioned MACD/KDJ sell-exit policy contract.

This module validates strategy intent only. It does not place orders or mutate a paper
ledger; runtime execution remains blocked until the combination-specific Session exists.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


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
