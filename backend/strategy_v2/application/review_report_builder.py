"""Assemble V2 post-hoc calculator outputs into the immutable ReviewReport contract."""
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
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _finding(
    *,
    category: str,
    summary: str,
    payload: Mapping[str, Any],
    source_id: str,
    severity: str = "info",
) -> ReviewFinding:
    payload_json = _canonical(payload)
    digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    evidence = EvidenceReference(
        evidence_id=f"review:{category}:{digest[:20]}",
        source_kind="review_calculation",
        source_id=source_id,
        scope=EvidenceScope.POST_HOC,
        payload_hash=digest,
        payload_json=payload_json,
    )
    finding_id = hashlib.sha256(f"{category}:{source_id}:{digest}".encode("utf-8")).hexdigest()
    return ReviewFinding(
        finding_id=finding_id,
        category=category,
        severity=severity,
        summary=summary,
        evidence=(evidence,),
        attributed=False,
        post_hoc=True,
    )


def build_review_report(
    *,
    report_id: str,
    run_id: str,
    snapshot_id: str,
    strategy_version_refs: Mapping[str, Mapping[str, Any]],
    generated_at: str,
    losses: Mapping[str, Any],
    missed_buys: Mapping[str, Any],
    missed_sells: Mapping[str, Any],
    metric_parameters: Mapping[str, Mapping[str, Any]] | None = None,
) -> ReviewReport:
    """Create a V2 report without inventing node attribution or online evidence."""
    parameters = metric_parameters or {}
    metrics = (
        ReviewMetricDefinition(
            metric_id="loss_attribution.v1",
            version=1,
            formula="V1 ordered multi-cause loss attribution, ported to V2",
            observation_window="trade holding period",
            price_basis="5-minute decision-frame close/low and recorded trade fills",
            uses_future_data=True,
            includes_costs=True,
            parameters=dict(parameters.get("loss_attribution", {})),
        ),
        ReviewMetricDefinition(
            metric_id="missed_buy.v1",
            version=1,
            formula="future maximum close within next 12 same-day 5-minute bars / current close - 1 >= 0.8%",
            observation_window="next 12 same-day 5-minute bars; current bar excluded",
            price_basis="5-minute close",
            uses_future_data=True,
            includes_costs=False,
            parameters=dict(parameters.get("missed_buy", {})),
        ),
        ReviewMetricDefinition(
            metric_id="missed_sell.v1",
            version=1,
            formula="holding-period peak close return >= 0.8% and peak-close return minus actual return >= 0.5%",
            observation_window="holding period plus up to 6 bars after peak close",
            price_basis="5-minute close; next same-day bar open for hypothetical take-profit estimate",
            uses_future_data=True,
            includes_costs=False,
            parameters=dict(parameters.get("missed_sell", {})),
        ),
    )

    findings: list[ReviewFinding] = []
    for item in losses.get("items", ()):
        causes = item.get("causes") or ["other"]
        findings.append(_finding(
            category="loss_attribution",
            summary=f"亏损交易 {item.get('code', '')}：{'、'.join(item.get('cause_labels') or causes)}",
            payload=item,
            source_id=str(item.get("trade_id") or item.get("code") or "unknown"),
            severity="warning",
        ))
    for item in missed_buys.get("items", ()):
        findings.append(_finding(
            category="missed_buy",
            summary=f"应买未买 {item.get('code', '')}：{item.get('reason') or item.get('status') or '机会未捕获'}",
            payload=item,
            source_id=f"{item.get('code', '')}:{item.get('at', '')}",
            severity="warning",
        ))
    for item in missed_sells.get("items", ()):
        findings.append(_finding(
            category="missed_sell",
            summary=f"应卖未卖 {item.get('code', '')}：顶部区域 {item.get('zone_bars', 0)} 根，阻断条件 {len(item.get('blocking') or [])} 项",
            payload=item,
            source_id=str(item.get("trade_id") or item.get("code") or "unknown"),
            severity="warning",
        ))

    metadata = {
        "calculator_summaries": {
            "losses": {key: value for key, value in losses.items() if key != "items"},
            "missed_buys": {key: value for key, value in missed_buys.items() if key not in {"items", "marks"}},
            "missed_sells": {key: value for key, value in missed_sells.items() if key not in {"items", "marks"}},
        },
        "marks": {
            "missed_buys": list(missed_buys.get("marks") or []),
            "missed_sells": list(missed_sells.get("marks") or []),
        },
        "finding_count": len(findings),
        "attribution_policy": "No AST/node attribution unless backed by a real node_evaluation evidence reference.",
        "evidence_policy": "All three calculator families are post-hoc and must not enter online decision evaluation.",
    }
    return ReviewReport(
        report_id=report_id,
        run_id=run_id,
        snapshot_id=snapshot_id,
        strategy_version_refs={key: dict(value) for key, value in strategy_version_refs.items()},
        metric_definitions=metrics,
        findings=tuple(findings),
        generated_at=generated_at,
        source="automatic",
        metadata_json=_canonical(metadata),
    )
