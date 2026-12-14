"""Read-only adapter importing V1 build_review output into V2 evidence contracts.

No V1 hindsight calculation is re-run here. The full legacy item and report
metadata are retained as canonical JSON, and missing node provenance remains
unattributed rather than being guessed.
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
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str, allow_nan=False,
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _object(value: Any, field: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    return value


def _positive_int(value: Any, default: int, field: str) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _number(value: Any, default: float, field: str) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be numeric")
    return float(value)


def _finding(
    *,
    kind: str,
    item: Mapping[str, Any],
    category: str,
    summary: str,
    scope: EvidenceScope,
    post_hoc: bool = False,
) -> ReviewFinding:
    payload_json = _canonical(item)
    payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    stable_key = _digest({"kind": kind, "item": item})
    source_id = str(item.get("trade_id") or item.get("code") or stable_key)
    observed_at = (
        item.get("at") or item.get("peak_at") or item.get("exit_at")
        or item.get("entry_at") or item.get("day")
    )
    evidence = EvidenceReference(
        evidence_id=f"legacy:{stable_key[:24]}",
        source_kind="legacy_review_item",
        source_id=source_id,
        scope=scope,
        observed_at=str(observed_at) if observed_at else None,
        symbol=str(item.get("code") or "") or None,
        payload_hash=payload_hash,
        payload_json=payload_json,
    )
    reasons = item.get("causes") or item.get("blocking") or item.get("missed") or []
    if isinstance(reasons, (str, bytes)):
        reasons = [reasons]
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
    """Convert a V1 build_review payload without fabricating provenance."""
    if not isinstance(legacy_report, Mapping):
        raise ValueError("legacy_report must be an object")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("exact V2 run_id and snapshot_id mapping are required")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise ValueError("exact V2 run_id and snapshot_id mapping are required")
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValueError("generated_at is required")
    if not isinstance(strategy_version_refs, Mapping):
        raise ValueError("strategy_version_refs must be an object")

    params = _object(legacy_report.get("params"), "params")
    losses = _object(legacy_report.get("losses"), "losses")
    missed_buys = _object(legacy_report.get("missed_buys"), "missed_buys")
    missed_sells = _object(legacy_report.get("missed_sells"), "missed_sells")

    findings: list[ReviewFinding] = []
    for item in losses.get("items") or []:
        if not isinstance(item, Mapping):
            raise ValueError("losses.items entries must be objects")
        labels = item.get("cause_labels") or item.get("causes") or []
        if isinstance(labels, (str, bytes)):
            labels = [labels]
        findings.append(_finding(
            kind="loss", item=item, category="loss_attribution",
            summary="；".join(str(value) for value in labels) or "V1 亏损归因（未提供原因）",
            scope=EvidenceScope.LEGACY_UNVERIFIED,
        ))

    for item in missed_buys.get("items") or []:
        if not isinstance(item, Mapping):
            raise ValueError("missed_buys.items entries must be objects")
        findings.append(_finding(
            kind="missed_buy", item=item, category="missed_buy",
            summary=str(item.get("reason") or f"V1 应买未买：{item.get('status_key', 'unknown')}"),
            scope=EvidenceScope.POST_HOC, post_hoc=True,
        ))

    for item in missed_sells.get("items") or []:
        if not isinstance(item, Mapping):
            raise ValueError("missed_sells.items entries must be objects")
        findings.append(_finding(
            kind="missed_sell", item=item, category="missed_sell",
            summary=str(item.get("note") or "V1 应卖未卖/卖出时机偏差"),
            scope=EvidenceScope.POST_HOC, post_hoc=True,
        ))

    swing_pct = _number(params.get("swing_pct"), 0.008, "params.swing_pct")
    horizon_bars = _positive_int(params.get("horizon_bars"), 12, "params.horizon_bars")
    sell_gap_pct = _number(params.get("sell_gap_pct"), 0.005, "params.sell_gap_pct")
    near_pct = _number(params.get("near_pct"), sell_gap_pct, "params.near_pct")
    near_bars = _positive_int(params.get("near_bars"), 6, "params.near_bars")

    metrics = (
        ReviewMetricDefinition(
            metric_id="legacy.missed_buy.swing_capture", version=1,
            formula=(
                "per trading day: forward_max(close[t+1:t+H]) / close[t] - 1 >= swing_pct; "
                "merge contiguous qualifying t into one episode; exclude occupied intervals"
            ),
            observation_window=f"next {horizon_bars} completed 5m bars within the same trading day",
            price_basis="V1 unadjusted 5m close; entry candidate close is excluded from forward maximum",
            uses_future_data=True, includes_costs=False,
            parameters={
                "swing_pct": swing_pct, "horizon_bars": horizon_bars,
                "last_entry": "RuleParams.last_entry",
                "merge_contiguous_episodes": True,
                "exclude_occupied": "held interval or BUY signal through order_valid_minutes",
                "classify_order": ["outside_pool", "blocked", "uncovered"],
                "monitor_pool_source": "pool events for the same trading day",
            },
        ),
        ReviewMetricDefinition(
            metric_id="legacy.missed_sell.gap", version=1,
            formula=(
                "prefilter trade.max_gain >= swing_pct and trade.max_gain - trade.ret >= sell_gap_pct; "
                "then require holding_period_peak_close / entry_price - 1 >= swing_pct and "
                "close_peak_gain - trade.ret >= sell_gap_pct; inspect subsequent bars until "
                "close < peak_close*(1-near_pct), bounded by near_bars"
            ),
            observation_window=(
                f"trade holding interval; top-zone inspection up to {near_bars} subsequent bars"
            ),
            price_basis=(
                "V1 highest holding-period close; realized trade return; "
                "take-profit estimate uses next same-day bar open"
            ),
            uses_future_data=True, includes_costs=False,
            parameters={
                "swing_pct": swing_pct, "sell_gap_pct": sell_gap_pct,
                "near_pct": near_pct, "near_bars": near_bars,
                "sell_requirements": "SELL_REQUIREMENTS; first two when require_break_prev_low is false",
                "too_fast": "no subsequent bar remains within the top-zone drawdown threshold",
                "late_fill": "top-zone sell requirements met but realized exit is later/worse",
            },
        ),
        ReviewMetricDefinition(
            metric_id="legacy.loss.primary_cause", version=1,
            formula=(
                "ordered V1 rule attribution over losing trades only; "
                "may assign multiple causes and first cause is primary"
            ),
            observation_window="entry decision frame plus entry-to-exit holding interval",
            price_basis="V1 decision-frame features, holding-period lows/volume/regime and recorded trade return",
            uses_future_data=True, includes_costs=False,
            parameters={
                "source": "stock_analysis.strategy_set_review.classify_losses",
                "loss_filter": "trade.pnl < 0",
                "missing_dataset_fallback": "other",
                "multi_cause": True,
                "primary_cause": "first cause in ordered evaluation",
                "aggregated_pnl_source": "recorded trade.pnl (fee treatment inherited from V1 run)",
            },
        ),
    )
    metadata = {
        "legacy_strategy_id": legacy_report.get("strategy_id"),
        "legacy_strategy_name": legacy_report.get("name"),
        "legacy_version": legacy_report.get("version"),
        "legacy_rules_digest": legacy_report.get("rules_digest"),
        "legacy_day": legacy_report.get("day"),
        "legacy_window": legacy_report.get("window") or {},
        "legacy_summary": legacy_report.get("summary") or {},
        "legacy_params": params,
        "legacy_notes": legacy_report.get("notes") or [],
        "legacy_report_hash": _digest(legacy_report),
        "legacy_report_json": _canonical(legacy_report),
    }
    return ReviewReport(
        report_id=f"legacy-review:{metadata['legacy_report_hash'][:24]}",
        run_id=run_id,
        snapshot_id=snapshot_id,
        strategy_version_refs=dict(strategy_version_refs),
        metric_definitions=metrics,
        findings=tuple(findings),
        generated_at=generated_at,
        source="legacy_import",
        metadata_json=_canonical(metadata),
    )
