"""Run all V2 post-hoc review calculators over one validated backtest context."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from backend.strategy_v2.application.review_calculators import (
    classify_losses, detect_missed_buys, detect_missed_sells,
)
from backend.strategy_v2.application.review_context_builder import ReviewRunContext
from backend.strategy_v2.application.review_report_builder import build_review_report


class ReviewCalculationService:
    def calculate(
        self,
        context: ReviewRunContext,
        *,
        report_id: str,
        generated_at: str,
    ) -> dict[str, Any]:
        losses = classify_losses(context.dataset, context.loss_settings, list(context.trades))
        missed_buys = detect_missed_buys(
            context.dataset, context.missed_buy_settings,
            list(context.trades), list(context.events),
        )
        missed_sells = detect_missed_sells(
            context.dataset, context.missed_sell_settings, list(context.trades),
        )
        parameters = {
            "loss_attribution": asdict(context.loss_settings),
            "missed_buy": asdict(context.missed_buy_settings),
            "missed_sell": asdict(context.missed_sell_settings),
            "signal_adapter": dict(context.signal_adapter_metadata),
        }
        report = build_review_report(
            report_id=report_id,
            run_id=context.run_id,
            snapshot_id=context.snapshot_id,
            strategy_version_refs=context.strategy_version_refs,
            generated_at=generated_at,
            losses=losses,
            missed_buys=missed_buys,
            missed_sells=missed_sells,
            metric_parameters=parameters,
        )
        return {
            "report": report,
            "calculations": {
                "losses": losses,
                "missed_buys": missed_buys,
                "missed_sells": missed_sells,
            },
            "source_bar_count": context.source_bar_count,
        }
