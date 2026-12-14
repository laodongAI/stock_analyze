"""Read-only adapter that imports V1 review reports into V2 evidence contracts.

This adapter does not re-run V1 hindsight calculations and never invents V2
node attribution. The caller must supply the exact V2 run/snapshot mapping.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from backend.strategy_v2.domain.review import (
    EvidenceReference,
    EvidenceScope,
    ReviewFinding,
    ReviewMetricDefinition,
    ReviewReport,
)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _finding(
    *,
    kind: str,
    item: Mapping[str, Any],
    category: str,
    summary: str,
    scope: EvidenceScope,
    post_hoc: bool = False,
) -> ReviewFinding:
    payload_hash = _digest(item)
    stable_key = _digest({"kind": kind, "item": item})
    source_id = str(item.get("trade_id") or item.get("code") or stable_key)
    evidence = EvidenceReference(
        evidence_id=f"legacy:{stable_key[:24]}",
        source_kind="legacy_review_item",
        source_id=source_id,
        scope=scope,
        observed_at=str(item.get("at") or item.get("peak_at") or item.get("exit_at") or "") or None,
        symbol=str(item.get("code") or "") or None,
        payload_hash=payload_hash,
    )
    reasons = item.get("causes") or item.get("blocking") or item.get("missed") or []
    reason_code = str(reasons[0]) if reasons else str(item.get("status_key") or kind)
    return ReviewFinding(
        finding_id=f"legacy:{stable_key[:24]}",
        category=category,
        severity="warning" if category in {"loss_attribution", "missed_sell"} else "info",
        summary=summary or kind,
        evidence=(evidence,),
        legacy_reason_code=reason_code,
        attributed=False,
        post_hoc=post_hoc,
    )


def adapt_legacy_review(
    legacy_report: Mapping[str, Any],
    *,
    run_id: str,
    snapshot_id: str,
    strategy_version_refs: Mapping[str, Mapping[str, Any]],
    generated_at: str,
) -> ReviewReport:
    """Convert a V1 build_review payload without fabricating missing provenance."""
    if not isinstance(legacy_report, Mapping):
        raise ValueError("legacy_report must be an object")
    if not run_id.strip() or not snapshot_id.strip():
        raise ValueError("exact V2 run_id and snapshot_id mapping are required")
    params = legacy_report.get("params") or {}
    findings: list[ReviewFinding] = []

    losses = legacy_report.get("losses") or {}
    for item in losses.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        labels = item.get("cause_labels") or item.get("causes") or []
        findings.append(_finding(
            kind="loss", item=item, category="loss_attribution",
            summary="；".join(str(value) for value in labels) or "V1 亏损归因（未提供原因）",
            scope=EvidenceScope.LEGACY_UNVERIFIED,
        ))

    missed_buys = legacy_report.get("missed_buys") or {}
    for item in missed_buys.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        findings.append(_finding(
            kind="missed_buy", item=item, category="missed_buy",
            summary=str(item.get("reason") or f"V1 应买未买：{item.get('status_key', 'unknown')}"),
            scope=EvidenceScope.POST_HOC, post_hoc=True,
        ))

    missed_sells = legacy_report.get("missed_sells") or {}
    for item in missed_sells.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        findings.append(_finding(
            kind="missed_sell", item=item, category="missed_sell",
            summary=str(item.get("note") or "V1 应卖未卖/卖出时机偏差"),
            scope=EvidenceScope.POST_HOC, post_hoc=True,
        ))

    metrics = (
        ReviewMetricDefinition(
            metric_id="legacy.missed_buy.swing_capture", version=1,
            formula="forward_max_close / current_close - 1 >= swing_pct",
            observation_window=f"{int(params.get('horizon_bars', 12))} completed 5m bars",
            price_basis="V1 unadjusted close",
            uses_future_data=True, includes_costs=False,
            parameters={"swing_pct": params.get("swing_pct", 0.008)},
        ),
        ReviewMetricDefinition(
            metric_id="legacy.missed_sell.gap", version=1,
            formula="max_close_gain - realized_trade_return >= sell_gap_pct",
            observation_window=f"holding period; top zone <= {int(params.get('near_bars', 6))} bars",
            price_basis="V1 close-based peak and recorded execution price",
            uses_future_data=True, includes_costs=False,
            parameters={
                "swing_pct": params.get("swing_pct", 0.008),
                "sell_gap_pct": params.get("sell_gap_pct", 0.005),
                "near_pct": params.get("near_pct", 0.005),
                "near_bars": params.get("near_bars", 6),
            },
        ),
        ReviewMetricDefinition(
            metric_id="legacy.loss.primary_cause", version=1,
            formula="V1 ordered rule-based loss cause classification",
            observation_window="entry-to-exit holding interval",
            price_basis="V1 recorded trade and decision-frame values",
            uses_future_data=True, includes_costs=True,
            parameters={"source": "stock_analysis.strategy_set_review.classify_losses"},
        ),
    )
    return ReviewReport(
        report_id=f"legacy-review:{_digest(legacy_report)[:24]}",
        run_id=run_id,
        snapshot_id=snapshot_id,
        strategy_version_refs=dict(strategy_version_refs),
        metric_definitions=metrics,
        findings=tuple(findings),
        generated_at=generated_at,
        source="legacy_import",
    )
