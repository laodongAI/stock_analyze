"""Application use cases for immutable V1 fusion strategy definitions."""
from __future__ import annotations

import re
import uuid
from typing import Any, Callable


class FusionStrategyDefinitionError(ValueError):
    """Invalid fusion strategy definition or execution configuration."""


class FusionStrategyDefinitionService:
    def __init__(
        self, *, catalog: Any, validate_config: Callable[[Any], dict[str, Any]],
        default_stop_loss: float, default_take_profit: float,
        ensure_research_presets: Callable[[], dict[str, Any]],
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self.catalog = catalog
        self.validate_config = validate_config
        self.default_stop_loss = default_stop_loss
        self.default_take_profit = default_take_profit
        self.ensure_research_presets = ensure_research_presets
        self.new_id = new_id or (lambda: uuid.uuid4().hex)

    def ensure_presets(self) -> dict[str, Any]:
        return self.ensure_research_presets()

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise FusionStrategyDefinitionError("请求体必须是对象")
        name = str(payload.get("name", "")).strip()
        if not name or len(name) > 80:
            raise FusionStrategyDefinitionError("策略名称不能为空且不能超过80个字符")
        description = str(payload.get("description", "")).strip()[:500]
        config = self.validate_config(payload.get("config"))
        execution = payload.get("execution") or {}
        if not isinstance(execution, dict):
            raise FusionStrategyDefinitionError("execution必须是对象")
        try:
            cash = float(execution.get("cash", 100000))
            stop_loss = float(execution.get("stop_loss", self.default_stop_loss))
            take_profit = float(execution.get("take_profit", self.default_take_profit))
            max_hold_bars = int(execution.get("max_hold_bars", 12))
        except (TypeError, ValueError) as exc:
            raise FusionStrategyDefinitionError(f"执行参数格式不合法：{exc}") from exc
        intraday_only = execution.get("intraday_only", True)
        if not 1000 <= cash <= 100_000_000:
            raise FusionStrategyDefinitionError("回测资金需在1000~1亿元之间")
        if not 0 < stop_loss <= 0.5 or not 0 <= take_profit <= 1:
            raise FusionStrategyDefinitionError("止损需在0~50%之间，止盈需在0~100%之间")
        if not 1 <= max_hold_bars <= 240 or not isinstance(intraday_only, bool):
            raise FusionStrategyDefinitionError("最长持有bar数或日内持有参数不合法")
        normalized_execution = {
            "cash": cash, "stop_loss": stop_loss, "take_profit": take_profit,
            "max_hold_bars": max_hold_bars, "intraday_only": intraday_only,
            "cost_model": "BOND_COST",
            "fill_rule": "signal_after_bar_close_next_executable_open",
        }
        strategy_id = str(payload.get("strategy_id") or self.new_id())
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", strategy_id):
            raise FusionStrategyDefinitionError("strategy_id格式不合法")
        saved = self.catalog.save(
            strategy_id, name, description, config, normalized_execution,
        )
        return {**saved, "ok": True}
