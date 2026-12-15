"""Application use cases for immutable fusion-strategy portfolio experiments."""
from __future__ import annotations

from typing import Any, Callable, Mapping

import pandas as pd


class FusionPortfolioBacktestError(ValueError):
    pass


class FusionPortfolioBacktestService:
    def __init__(
        self, *, catalog: Any, parse_codes: Callable, fetch_bond_bars: Callable,
        fetch_stock_bars: Callable, fetch_index_bars: Callable,
        bond_stock_mapping: Callable, build_signals: Callable,
        run_portfolio: Callable, run_ablation: Callable, logger: Any,
    ):
        self.catalog = catalog
        self.fetch_bond_bars, self.fetch_stock_bars = fetch_bond_bars, fetch_stock_bars
        self.fetch_index_bars, self.bond_stock_mapping = fetch_index_bars, bond_stock_mapping
        self.build_signals, self.run_portfolio = build_signals, run_portfolio
        self.run_ablation, self.logger = run_ablation, logger

    def _definition(self, body: Mapping[str, Any]) -> tuple[str, dict]:
        strategy_id = str(body.get("strategy_id", "")).strip()
        version = body.get("version")
        definition = self.catalog.get(strategy_id, int(version) if version is not None else None)
        if not definition:
            raise FusionPortfolioBacktestError("未找到指定融合策略版本")
        return strategy_id, definition

    def _codes(self, body: Mapping[str, Any], message: str) -> list[str]:
        raw = body.get("codes", [])
        if isinstance(raw, str):
            raw = raw.replace("，", ",").split(",")
        if not isinstance(raw, (list, tuple)):
            raise FusionPortfolioBacktestError("codes必须是代码数组或逗号分隔字符串")
        codes = list(dict.fromkeys(str(value).strip() for value in raw if str(value).strip()))
        if len(codes) > 10:
            raise FusionPortfolioBacktestError("最多选择10只可转债")
        invalid = [code for code in codes if len(code) != 6 or not code.isdigit()]
        if invalid:
            raise FusionPortfolioBacktestError("代码必须是6位数字：" + "、".join(invalid))
        if len(codes) < 2:
            raise FusionPortfolioBacktestError(message)
        return codes
    def _load_data(self, codes: list[str]) -> tuple[dict, dict, list]:
        frames, stock_frames, skipped = {}, {}, []
        for code in codes:
            try:
                frame = self.fetch_bond_bars(code, "5")
                if frame is None or len(frame) < 60:
                    skipped.append(f"{code}:5分钟数据不足60根")
                    continue
                frames[code] = frame
                stock_frame = None
                try:
                    stock_code = self.bond_stock_mapping(code).get("stock_code")
                    if stock_code:
                        stock_frame = self.fetch_stock_bars(stock_code, "5")
                except Exception:
                    self.logger.exception("融合实验读取正股行情失败 code=%s", code)
                stock_frames[code] = stock_frame
            except Exception as exc:
                self.logger.warning("融合实验读取转债行情失败 code=%s error=%s", code, exc)
                skipped.append(f"{code}:行情读取失败")
        return frames, stock_frames, skipped

    def _prepared_signals(self, definition: dict, frames: dict, stock_frames: dict):
        prepared, overrides, linkage, ranges = {}, {}, {}, {}
        for code, frame in frames.items():
            signals = self.build_signals(frame, definition["config"], stock_bars=stock_frames.get(code))
            bars = signals["bars"].reset_index(drop=True)
            bars["date"] = pd.to_datetime(bars["datetime"]).dt.normalize()
            prepared[code] = bars
            ranges[code] = [str(bars["datetime"].iloc[0]), str(bars["datetime"].iloc[-1])]
            overrides[code] = {
                "entry": signals["entry"].reset_index(drop=True).tolist(),
                "exit": signals["exit_sig"].reset_index(drop=True).tolist(),
            }
            linkage[code] = {
                "available": signals["stock_linkage_available"],
                "match_ratio": signals["stock_linkage_match_ratio"],
                "data_coverage": signals.get("stock_linkage_data_coverage"),
                "missing_bars": signals.get("stock_linkage_missing_bars"),
            }
        return prepared, overrides, linkage, ranges

    def portfolio(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "融合组合回测至少选择2只可转债")
        execution = definition["execution"]
        cash = float(body.get("cash", execution["cash"]))
        max_positions = int(body.get("max_positions", 5))
        max_position_pct = float(body.get("max_position_pct", 0.2))
        max_total_exposure = float(body.get("max_total_exposure", 0.95))
        if not 1000 <= cash <= 100_000_000:
            raise FusionPortfolioBacktestError("组合资金需在1000~1亿元之间")
        if not 1 <= max_positions <= 20:
            raise FusionPortfolioBacktestError("最大持仓数需在1~20之间")
        if not 0.01 <= max_position_pct <= 1 or not 0.01 <= max_total_exposure <= 1:
            raise FusionPortfolioBacktestError("单券仓位或组合总仓位上限不合法")
        frames, stock_frames, skipped = self._load_data(codes)
        prepared, overrides, linkage, ranges = self._prepared_signals(definition, frames, stock_frames)
        if len(prepared) < 2:
            raise FusionPortfolioBacktestError(
                f"有效转债不足2只，无法执行组合回测（跳过：{';'.join(skipped)}）"
            )
        params = self._minute_params(float(execution["stop_loss"]), float(execution["take_profit"]))
        result = self.run_portfolio(
            prepared, params, "off", cash, None, None, 48 * 242,
            entry_mode="breakout", max_positions=max_positions,
            max_position_pct=max_position_pct, max_total_exposure=max_total_exposure,
            signal_overrides=overrides, max_hold_bars=int(execution["max_hold_bars"]),
            intraday_only=bool(execution.get("intraday_only", True)),
        )
        result.update({
            "strategy": definition["name"], "strategy_id": strategy_id,
            "strategy_version": definition["version"], "codes": list(prepared),
            "skipped": skipped, "data_ranges": ranges, "stock_linkage": linkage,
            "execution": execution,
            "note": "共享现金组合回测；同时刻信号按放量强度降序、代码升序分配资金；信号收盘确认后下一可执行bar开盘成交。",
        })
        return result

    def ablation(self, body: Mapping[str, Any]) -> dict:
        strategy_id, definition = self._definition(body)
        codes = self._codes(body, "消融实验至少选择2只可转债")
        execution = definition["execution"]
        frames, stock_frames, skipped = self._load_data(codes)
        if len(frames) < 2:
            raise FusionPortfolioBacktestError(f"有效转债不足2只（跳过：{';'.join(skipped)}）")
        result = self.run_ablation(
            frames, stock_frames, list(frames), definition["config"],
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

    @staticmethod
    def _minute_params(stop_loss: float, take_profit: float):
        from dataclasses import replace
        from stock_analysis.config import BOND_MINUTE_PARAMS
        return replace(BOND_MINUTE_PARAMS, stop_loss=stop_loss, take_profit=take_profit)


__all__ = ["FusionPortfolioBacktestError", "FusionPortfolioBacktestService"]
