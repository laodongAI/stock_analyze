"""Deterministic point-in-time full-universe candidate snapshot builder.

The builder is application logic: storage, bond/stock/index feature calculation and
cross-asset alignment are injected. Missing metadata or untrusted features exclude
a candidate with an explicit reason; missing data is never replaced with zero.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import math
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.multi_timeframe_reversal import (
    reversal_selection_factors,
)
from backend.strategy_v2.application.selection_scoring import rank_candidates
from backend.strategy_v2.application.selection_hard_filters import evaluate_hard_filters

REQUIRED_TIMEFRAMES = ("5m", "15m", "30m", "60m")
REQUIRED_ASSETS = ("bond", "stock", "index")
EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


class CandidateUniverseContractError(ValueError):
    """The requested candidate snapshot identity or point-in-time contract is invalid."""


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False, default=str,
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


class CandidateUniverseSnapshotBuilder:
    """Build one complete, deterministic Top-N candidate view for one market snapshot.

    feature_loader(member, as_of) must return an AlignedMultiTimeframeAssetSet
    (or a structurally equivalent object) with groups for all four periods.
    metadata_resolver(member, as_of) must provide amount, history_days and lifecycle
    evidence from point-in-time sources. Both are deliberately required injections.
    """

    def __init__(
        self,
        *,
        feature_loader: Callable[[Mapping[str, Any], datetime], Any],
        metadata_resolver: Callable[[Mapping[str, Any], datetime], Mapping[str, Any]],
        top_n: int = 10,
        snapshot_repository: Any | None = None,
    ) -> None:
        if not callable(feature_loader) or not callable(metadata_resolver):
            raise ValueError("candidate_universe_resolvers_required")
        if top_n < 1 or top_n > 100:
            raise ValueError("candidate_universe_top_n_out_of_range")
        self.feature_loader = feature_loader
        self.metadata_resolver = metadata_resolver
        self.top_n = top_n
        self.snapshot_repository = snapshot_repository

    @staticmethod
    def _alignment_features(aligned: Any) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        features: dict[str, Any] = {}
        provenance: dict[str, Any] = {}
        reasons: list[str] = []
        groups = getattr(aligned, "groups", None)
        if not isinstance(groups, Mapping) or set(groups) != set(REQUIRED_TIMEFRAMES):
            return {}, {}, ["MTF_TIMEFRAME_COVERAGE_INCOMPLETE"]
        for timeframe in REQUIRED_TIMEFRAMES:
            group = groups[timeframe]
            if getattr(group, "alignment_status", None) not in {"exact", "within_tolerance"}:
                reasons.append(f"ASSET_ALIGNMENT_INVALID:{timeframe}")
                continue
            members = getattr(group, "members", None)
            if not isinstance(members, Mapping) or set(members) != set(REQUIRED_ASSETS):
                reasons.append(f"ASSET_COVERAGE_INCOMPLETE:{timeframe}")
                continue
            for asset in REQUIRED_ASSETS:
                snapshot = members[asset]
                if getattr(snapshot, "timeframe", None) != timeframe:
                    reasons.append(f"TIMEFRAME_MISMATCH:{asset}:{timeframe}")
                    continue
                if getattr(snapshot, "closed_bar", False) is not True:
                    reasons.append(f"UNCOMPLETED_BAR:{asset}:{timeframe}")
                values = getattr(snapshot, "values", {})
                validity = getattr(snapshot, "feature_validity", {})
                freshness = getattr(snapshot, "feature_fresh", {})
                warmup = getattr(snapshot, "feature_warmup_complete", {})
                raw_provenance = getattr(snapshot, "feature_provenance", {})
                if not isinstance(values, Mapping):
                    reasons.append(f"FEATURE_VALUES_INVALID:{asset}:{timeframe}")
                    continue
                prefix = "" if asset == "bond" else f"{asset}_"
                for key, value in values.items():
                    output_key = f"{prefix}{key}_{timeframe}"
                    numeric = _finite(value)
                    features[output_key] = numeric if numeric is not None else value
                    provenance[output_key] = {
                        "asset": asset,
                        "timeframe": timeframe,
                        "as_of": getattr(snapshot, "as_of", None).isoformat()
                        if getattr(snapshot, "as_of", None) else None,
                        "bar_timestamp": getattr(snapshot, "bar_timestamp", None).isoformat()
                        if getattr(snapshot, "bar_timestamp", None) else None,
                        "source": getattr(snapshot, "source", None),
                        "source_revision": getattr(snapshot, "source_revision", None),
                        "price_basis": getattr(snapshot, "price_basis", None),
                        "valid": bool(validity.get(key, False)),
                        "fresh": bool(freshness.get(key, False)),
                        "warmup_complete": bool(warmup.get(key, False)),
                        "feature": dict(raw_provenance.get(key, {}))
                        if isinstance(raw_provenance, Mapping)
                        and isinstance(raw_provenance.get(key), Mapping) else {},
                    }
        return features, provenance, reasons

    @staticmethod
    def _stock_linkage(features: Mapping[str, Any]) -> dict[str, Any] | None:
        bond_5 = _finite(features.get("macd_hist_5m"))
        stock_5 = _finite(features.get("stock_macd_hist_5m"))
        bond_15 = _finite(features.get("macd_hist_15m"))
        stock_15 = _finite(features.get("stock_macd_hist_15m"))
        if None in (bond_5, stock_5, bond_15, stock_15):
            return None
        agreements = int((bond_5 >= 0) == (stock_5 >= 0)) + int(
            (bond_15 >= 0) == (stock_15 >= 0)
        )
        # Score measures direction agreement only; it is not a return correlation.
        return {
            "direction_agreement_5m": (bond_5 >= 0) == (stock_5 >= 0),
            "direction_agreement_15m": (bond_15 >= 0) == (stock_15 >= 0),
            "alignment_score": agreements / 2.0,
            "method": "macd_histogram_sign_agreement",
            "is_correlation": False,
        }

    def build(
        self,
        *,
        universe_snapshot: Mapping[str, Any],
        market_snapshot_id: str,
        as_of: datetime,
        selection_contract: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            raise CandidateUniverseContractError("candidate_as_of_timezone_missing")
        if not market_snapshot_id or not isinstance(market_snapshot_id, str):
            raise CandidateUniverseContractError("market_snapshot_id_missing")
        if not isinstance(universe_snapshot, Mapping):
            raise CandidateUniverseContractError("universe_snapshot_invalid")
        snapshot_date = str(universe_snapshot.get("snapshot_date") or "")
        exchange_date = as_of.astimezone(EXCHANGE_TZ).date().isoformat()
        if not snapshot_date or snapshot_date != exchange_date:
            raise CandidateUniverseContractError("universe_snapshot_not_exact_decision_date")
        captured_at = universe_snapshot.get("captured_at")
        if not isinstance(captured_at, str) or not captured_at.strip():
            raise CandidateUniverseContractError("universe_snapshot_capture_time_missing")
        try:
            captured_stamp = datetime.fromisoformat(
                captured_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise CandidateUniverseContractError("universe_snapshot_capture_time_invalid") from exc
        if captured_stamp.tzinfo is None or captured_stamp.utcoffset() is None:
            raise CandidateUniverseContractError("universe_snapshot_capture_timezone_missing")
        if captured_stamp > as_of:
            raise CandidateUniverseContractError("universe_snapshot_captured_after_decision")
        universe_id = str(universe_snapshot.get("snapshot_id") or "")
        members = universe_snapshot.get("members")
        if not isinstance(selection_contract, Mapping):
            raise CandidateUniverseContractError("selection_contract_missing")
        if not universe_id or not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
            raise CandidateUniverseContractError("universe_snapshot_identity_or_members_missing")
        if len(members) != int(universe_snapshot.get("member_count", -1)):
            raise CandidateUniverseContractError("universe_snapshot_member_count_mismatch")

        eligible: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        batch_features: Mapping[str, Any] = {}
        batch_error: Exception | None = None
        batch_loader = getattr(self.feature_loader, "load_many", None)
        if callable(batch_loader):
            try:
                batch_features = batch_loader(members, as_of)
            except Exception as exc:
                # A failed universe batch must not silently fall back to N per-bond
                # reads, which would hide the failure and repeat shared SQL work.
                batch_error = exc
        for raw_member in sorted(
            members,
            key=lambda item: str(item.get("code", "")) if isinstance(item, Mapping) else "",
        ):
            if not isinstance(raw_member, Mapping):
                excluded.append({"symbol": None, "reasons": ["UNIVERSE_MEMBER_INVALID"]})
                continue
            symbol = str(raw_member.get("code") or "").strip()
            reasons: list[str] = []
            if not symbol:
                reasons.append("BOND_CODE_MISSING")
            stock_code = str(raw_member.get("stock_code") or "").strip()
            if not stock_code:
                reasons.append("ASOF_STOCK_MAPPING_MISSING")
            try:
                metadata = self.metadata_resolver(raw_member, as_of)
            except Exception as exc:
                metadata = {}
                reasons.append(f"METADATA_UNAVAILABLE:{type(exc).__name__}")
            amount = _finite(metadata.get("amount") if isinstance(metadata, Mapping) else None)
            history_days = _finite(metadata.get("history_days") if isinstance(metadata, Mapping) else None)
            lifecycle = str(metadata.get("lifecycle_status") or "UNKNOWN") if isinstance(metadata, Mapping) else "UNKNOWN"
            if amount is None or amount <= 0:
                reasons.append("AMOUNT_MISSING_OR_INVALID")
            if history_days is None or history_days < 1:
                reasons.append("HISTORY_DAYS_MISSING_OR_INVALID")
            if lifecycle != "ACTIVE":
                reasons.append(f"LIFECYCLE_NOT_ACTIVE:{lifecycle}")
            if reasons:
                excluded.append({"symbol": symbol or None, "reasons": sorted(set(reasons))})
                continue
            try:
                if batch_error is not None:
                    raise RuntimeError("UNIVERSE_BATCH_FEATURE_LOAD_FAILED") from batch_error
                if callable(batch_loader):
                    aligned = batch_features.get(symbol) if isinstance(batch_features, Mapping) else None
                    if isinstance(aligned, Exception):
                        raise aligned
                    if aligned is None:
                        raise ValueError("UNIVERSE_BATCH_FEATURE_MISSING")
                else:
                    aligned = self.feature_loader(raw_member, as_of)
                features, provenance, feature_issues = self._alignment_features(aligned)
                reasons.extend(feature_issues)
                if getattr(aligned, "as_of", None) != as_of:
                    reasons.append("ALIGNED_MARKET_ASOF_MISMATCH")
                required_feature_keys = (
                    "macd_hist_5m", "macd_hist_15m", "volume_ratio_same_slot_5m",
                    "support_distance_pct_5m", "resistance_distance_pct_5m",
                    "risk_reward_to_resistance_5m",
                    "volume_profile_support_distance_pct_5m",
                    "volume_profile_resistance_distance_pct_5m",
                    "support_touch_count_5m", "resistance_touch_count_5m",
                    "stock_macd_hist_5m", "stock_macd_hist_15m",
                )
                for key in required_feature_keys:
                    evidence = provenance.get(key)
                    if features.get(key) is None:
                        reasons.append(f"FEATURE_VALUE_MISSING:{key}")
                    elif not isinstance(evidence, Mapping) or not (
                        evidence.get("valid") is True
                        and evidence.get("fresh") is True
                        and evidence.get("warmup_complete") is True
                    ):
                        reasons.append(f"FEATURE_QUALITY_GATE_FAILED:{key}")
                stock_linkage = self._stock_linkage(features)
                if stock_linkage is None:
                    reasons.append("STOCK_LINKAGE_FEATURES_UNAVAILABLE")
            except Exception as exc:
                features, provenance, stock_linkage = {}, {}, None
                reasons.append(f"MTF_FEATURES_UNAVAILABLE:{type(exc).__name__}")
            contract_hard_filters = selection_contract.get("hard_filters")
            if contract_hard_filters is None:
                filters = selection_contract.get("filters")
                contract_hard_filters = (
                    filters.get("hard_filters") if isinstance(filters, Mapping) else None
                )
            if isinstance(contract_hard_filters, Mapping):
                hard_filter_config = {
                    key: value for key, value in contract_hard_filters.items()
                    if key != "enabled"
                }
            else:
                hard_filter_config = None
            hard_filter_candidate = {
                "is_redeem_announced": metadata.get("is_redeem_announced"),
                "redeem_days_remaining": metadata.get("redeem_days_remaining"),
                "avg_amount_5d": metadata.get("avg_amount_5d"),
                "remaining_size": metadata.get("remaining_size"),
                "price": _finite(features.get("close_5m")),
                "premium_pct": metadata.get("premium_pct"),
                "is_stock_st": metadata.get("is_stock_st"),
                "credit_rating": metadata.get("credit_rating"),
                "delisting_risk": metadata.get("delisting_risk"),
                "is_suspended": metadata.get("is_suspended"),
                "months_to_maturity": metadata.get("months_to_maturity"),
                "failed_repricing_consecutive_limit_down": metadata.get(
                    "failed_repricing_consecutive_limit_down"
                ),
            }
            hard_filter_evidence = evaluate_hard_filters(
                hard_filter_candidate, hard_filter_config,
            )
            if not hard_filter_evidence["passed"]:
                reasons.extend(hard_filter_evidence["reasons"])
            if reasons:
                excluded.append({"symbol": symbol, "reasons": sorted(set(reasons))})
                continue
            factors = reversal_selection_factors(features)
            factors["stock_linkage_alignment"] = stock_linkage["alignment_score"]
            eligible.append({
                "symbol": symbol,
                "name": str(raw_member.get("name") or ""),
                "stock_code": stock_code,
                "stock_name": str(raw_member.get("stock_name") or ""),
                "amount": amount,
                "history_days": int(history_days),
                "price": _finite(features.get("close_5m")),
                "premium_pct": _finite(metadata.get("premium_pct")),
                "is_redeem_announced": metadata.get("is_redeem_announced"),
                "redeem_days_remaining": _finite(metadata.get("redeem_days_remaining")),
                "avg_amount_5d": _finite(metadata.get("avg_amount_5d")),
                "remaining_size": _finite(metadata.get("remaining_size")),
                "is_stock_st": metadata.get("is_stock_st"),
                "credit_rating": metadata.get("credit_rating"),
                "delisting_risk": metadata.get("delisting_risk"),
                "is_suspended": metadata.get("is_suspended"),
                "months_to_maturity": _finite(metadata.get("months_to_maturity")),
                "failed_repricing_consecutive_limit_down": _finite(
                    metadata.get("failed_repricing_consecutive_limit_down")
                ),
                "lifecycle_status": lifecycle,
                "hard_filter_evidence": hard_filter_evidence,
                "metadata_provenance": dict(metadata.get("metadata_provenance") or {}),
                "metadata_unavailable_reasons": dict(metadata.get("metadata_unavailable_reasons") or {}),
                "industry": raw_member.get("industry"),
                "stock_linkage": stock_linkage,
                "reversal_features": features,
                "factor_values": factors,
                "feature_provenance": provenance,
                "market_snapshot_id": market_snapshot_id,
                "universe_snapshot_id": universe_id,
                "as_of": as_of.isoformat(),
            })
        # Use the same frozen percentile/weight semantics as the decision pipeline.
        contract = dict(selection_contract)
        contract["target_count"] = min(int(contract.get("target_count", self.top_n)), self.top_n)
        contract["max_count"] = min(int(contract.get("max_count", contract["target_count"])), self.top_n)
        contract["min_count"] = min(int(contract.get("min_count", 1)), contract["target_count"])
        ranked_result = rank_candidates(
            contract, eligible, snapshot_id=market_snapshot_id,
        )
        gate = contract.get("execution_gate")
        parity = contract.get("parity")
        execution_gate_ready = (
            isinstance(gate, Mapping) and gate.get("status") == "approved"
            and isinstance(parity, Mapping) and parity.get("status") == "proven"
            and contract.get("native_evaluator_ready") is True
        )
        execution_gate_blockers = [] if execution_gate_ready else [
            "NATIVE_EVALUATOR_NOT_APPROVED"
            if contract.get("native_evaluator_ready") is not True else "",
            "V1_V2_PARITY_NOT_PROVEN"
            if not isinstance(parity, Mapping) or parity.get("status") != "proven" else "",
            "EXECUTION_GATE_NOT_APPROVED"
            if not isinstance(gate, Mapping) or gate.get("status") != "approved" else "",
        ]
        execution_gate_blockers = [item for item in execution_gate_blockers if item]
        selected_by_symbol = {item["symbol"]: item for item in eligible}
        def enrich_ranked(scored):
            row = dict(selected_by_symbol[scored["symbol"]])
            row["selection_score"] = scored["score"]
            row["factor_scores"] = scored["factor_scores"]
            return row

        ranked_candidates = [
            enrich_ranked(scored) for scored in ranked_result.candidates
        ]
        selected = [
            enrich_ranked(scored) for scored in ranked_result.selected
        ]
        excluded.extend(
            {"symbol": item["symbol"], "reasons": item["reasons"]}
            for item in ranked_result.excluded
        )
        payload = {
            "market_snapshot_id": market_snapshot_id,
            "universe_snapshot_id": universe_id,
            "as_of": as_of.isoformat(),
            "top_n": self.top_n,
            "selection_status": ranked_result.status,
            "selection_blockers": list(ranked_result.blockers),
            "execution_gate_blockers": execution_gate_blockers,
            "execution_gate_status": gate.get("status") if isinstance(gate, Mapping) else "missing",
            "universe_member_count": len(members),
            "eligible_count": len(eligible),
            "ranked_count": len(ranked_candidates),
            "excluded_count": len(excluded),
            "ranked_candidates": ranked_candidates,
            "candidates": selected,
            "excluded": sorted(excluded, key=lambda item: str(item["symbol"])),
        }
        result = {
            **payload,
            "candidate_universe_snapshot_id": _canonical_hash(payload),
            "content_sha256": _canonical_hash(payload),
            "complete": True,
            "entry_authorized": (
                bool(selected) and ranked_result.execution_ready and execution_gate_ready
            ),
            "exclusion_reason_counts": {
                reason: sum(reason in item["reasons"] for item in excluded)
                for reason in sorted({reason for item in excluded for reason in item["reasons"]})
            },
        }
        if self.snapshot_repository is not None:
            source_revisions: dict[str, str] = {
                "universe_membership": str(universe_snapshot.get("content_sha256") or ""),
            }
            feature_revision_index: dict[str, str] = {}
            metadata_revision_index: dict[str, str] = {}
            for row in eligible:
                for feature_key, evidence in row.get("feature_provenance", {}).items():
                    if isinstance(evidence, Mapping) and evidence.get("source_revision"):
                        feature_revision_index[
                            f"{row['symbol']}:{feature_key}"
                        ] = str(evidence["source_revision"])
                for field, evidence in row.get("metadata_provenance", {}).items():
                    if isinstance(evidence, Mapping) and evidence.get("observed_at"):
                        metadata_revision_index[
                            f"{row['symbol']}:{field}"
                        ] = _canonical_hash(dict(evidence))
            if feature_revision_index:
                source_revisions["feature_revision_index"] = _canonical_hash(feature_revision_index)
            if metadata_revision_index:
                source_revisions["metadata_revision_index"] = _canonical_hash(metadata_revision_index)
            if not source_revisions["universe_membership"]:
                raise CandidateUniverseContractError("universe_snapshot_content_hash_missing")
            market_payload = {
                "market_snapshot_id": market_snapshot_id,
                "as_of": as_of.isoformat(),
                "universe_snapshot": {
                    "snapshot_id": universe_id,
                    "snapshot_date": snapshot_date,
                    "content_sha256": universe_snapshot.get("content_sha256"),
                    "member_count": len(members),
                },
                "feature_revision_index": feature_revision_index,
                "metadata_revision_index": metadata_revision_index,
            }
            self.snapshot_repository.persist_market_snapshot(
                market_snapshot_id=market_snapshot_id,
                as_of=as_of.isoformat(),
                universe_snapshot_id=universe_id,
                source_revisions=source_revisions,
                feature_contract={
                    "timeframes": list(REQUIRED_TIMEFRAMES),
                    "assets": list(REQUIRED_ASSETS),
                    "selection_contract_hash": _canonical_hash(selection_contract),
                },
                payload=market_payload,
            )
            self.snapshot_repository.persist_candidate_snapshot(result)
        return result


__all__ = ["CandidateUniverseContractError", "CandidateUniverseSnapshotBuilder"]
