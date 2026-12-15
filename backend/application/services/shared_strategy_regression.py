"""Application use case for shared-runtime historical strategy regression."""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd


class SharedStrategyRegressionService:
    def __init__(self, gateway: Any, *, bond_cost: Any) -> None:
        self._gateway = gateway
        self._bond_cost = bond_cost

    def run(self, code: str, body: Mapping[str, Any]) -> dict[str, Any]:
        strategy_id = str(body.get("strategy_id", "")).strip()
        version = int(body.get("strategy_version", 0))
        if not strategy_id or version < 1:
            raise ValueError("必须指定有效的策略ID和版本")
        definition = self._gateway.load_strategy(strategy_id, version)
        if not definition:
            raise ValueError("策略版本不存在")

        inputs = self._gateway.load_market_inputs(code)
        bond_1m = inputs.get("bond_1m")
        if bond_1m is None or bond_1m.empty:
            raise ValueError("该转债没有可用的1分钟历史行情")
        start, end = body.get("start"), body.get("end")
        start_at = pd.Timestamp(start) if start else None
        end_at = pd.Timestamp(end) if end else None
        if end_at is not None and len(str(end).strip()) == 10:
            end_at = end_at + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("回归开始时间不能晚于结束时间")
        if start_at is not None:
            bond_1m = bond_1m[pd.to_datetime(bond_1m["datetime"]) >= start_at]
        if end_at is not None:
            bond_1m = bond_1m[pd.to_datetime(bond_1m["datetime"]) <= end_at]
        if len(bond_1m) < 60:
            raise ValueError(f"回归区间内1分钟行情不足60根：{len(bond_1m)}")

        listing_date, bond_status = self._gateway.load_profile(code)
        config = definition.get("config") or {}
        if not config:
            raise ValueError("策略配置为空，无法执行统一回归")
        execution, risk = definition.get("execution") or {}, definition.get("risk") or {}
        strategy_max_quantity = int(execution.get("paper_quantity") or 0)
        if strategy_max_quantity < 50:
            raise ValueError("该策略未配置有效的分批模拟仓位上限paper_quantity（至少50张）")

        method_config = self._gateway.load_method_config(strategy_id, version)
        configured_quantity = int(method_config[1]) if method_config else strategy_max_quantity
        max_position_quantity = int(body.get("max_position_quantity", configured_quantity))
        if max_position_quantity < 50 or max_position_quantity > strategy_max_quantity:
            raise ValueError("回归最大持仓张数必须至少50张且不能超过策略版本paper_quantity")
        initial_cash = float(body.get(
            "initial_cash", method_config[0] if method_config else 100_000))
        if not 1_000 <= initial_cash <= 100_000_000:
            raise ValueError("回归初始资金需在1000至1亿元之间")
        stop_loss_pct = execution.get("stop_loss_pct", risk.get("stop_loss_pct"))
        if stop_loss_pct is None:
            raise ValueError("该策略未配置止损比例，无法按实盘相同的单笔风险预算进行历史回归")

        max_single_position_ratio = float(body.get(
            "max_single_position_ratio", method_config[2] if method_config else 0.5))
        max_total_exposure = float(body.get(
            "max_total_exposure", method_config[3] if method_config else 0.5))
        max_daily_loss_ratio = float(body.get(
            "max_daily_loss_ratio", method_config[4] if method_config else 0.03))
        max_trade_risk_ratio = float(body.get(
            "max_trade_risk_ratio", method_config[5] if method_config else 0.02))
        result = self._gateway.execute(
            bond_1m, stock_1m=inputs.get("stock_1m"),
            market_5m=inputs.get("market_5m"), market_15m=inputs.get("market_15m"),
            previous_day=inputs.get("previous_day"), daily_bars=inputs.get("daily_bars"),
            listing_date=listing_date, bond_status=bond_status,
            strategy_config=config, max_position_quantity=max_position_quantity,
            initial_cash=initial_cash,
            commission=float(body.get("commission", self._bond_cost.commission)),
            min_commission=float(body.get("min_commission", self._bond_cost.min_commission)),
            slippage=float(body.get("slippage", self._bond_cost.slippage)),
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
            "name": definition.get("name"), "rule_version": "intraday_v1",
            "paper_account_id": f"{strategy_id}@{version}",
        }
        override_keys = {
            "initial_cash", "max_position_quantity", "max_single_position_ratio",
            "max_total_exposure", "max_daily_loss_ratio", "max_trade_risk_ratio",
        }
        result["execution_model"]["configuration_source"] = (
            "saved_live_method_with_request_overrides"
            if method_config and any(key in body for key in override_keys)
            else "saved_live_method" if method_config else "strategy_defaults"
        )
        result["execution_model"]["account_initial_cash"] = initial_cash
        result["execution_model"]["max_position_quantity"] = max_position_quantity
        metrics = result["metrics"]
        try:
            self._gateway.record(
                "shared_intraday", code, "1m",
                {**metrics, "trades": metrics.get("closed_trades", 0)},
                strategy=f"{strategy_id}@{version}",
                detail={
                    "data_range": result["data_range"], "bars": result["bars"],
                    "strategy_id": strategy_id, "strategy_version": version,
                    "execution_model": result["execution_model"],
                },
            )
        except Exception:
            # Historical run persistence is best-effort, matching the existing
            # API contract: a completed calculation must not be discarded.
            pass
        return result


__all__ = ["SharedStrategyRegressionService"]
