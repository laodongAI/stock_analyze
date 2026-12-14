"""Immutable review evidence contracts shared by automatic and manual review.

Review-time observations are explicitly separated from point-in-time decision
evidence. Post-hoc evidence must never be fed back into live strategy evaluation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timezone
from typing import Any, Mapping


class EvidenceScope(str, Enum):
    AS_OF_DECISION = "as_of_decision"
    POST_HOC = "post_hoc"
    LEGACY_UNVERIFIED = "legacy_unverified"


@dataclass(frozen=True, slots=True)
class EvidenceReference:
    evidence_id: str
    source_kind: str
    source_id: str
    scope: EvidenceScope
    observed_at: str | None = None
    data_as_of: str | None = None
    symbol: str | None = None
    timeframe: str | None = None
    payload_hash: str | None = None
    payload_json: str | None = None

    def __post_init__(self) -> None:
        for name in ("evidence_id", "source_kind", "source_id"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} must be non-empty")
        if self.scope is EvidenceScope.AS_OF_DECISION:
            if not self.data_as_of:
                raise ValueError("as_of_decision evidence requires data_as_of")
            if self.observed_at:
                try:
                    observed = datetime.fromisoformat(self.observed_at.replace("Z", "+00:00"))
                    as_of = datetime.fromisoformat(self.data_as_of.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError("decision evidence timestamps must be ISO-8601") from exc
                if observed.tzinfo is None or as_of.tzinfo is None:
                    raise ValueError("decision evidence timestamps must include timezone")
                if observed.astimezone(timezone.utc) > as_of.astimezone(timezone.utc):
                    raise ValueError("decision evidence cannot be observed after data_as_of")


@dataclass(frozen=True, slots=True)
class ReviewMetricDefinition:
    metric_id: str
    version: int
    formula: str
    observation_window: str
    price_basis: str
    uses_future_data: bool
    includes_costs: bool = False
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (not self.metric_id.strip() or not isinstance(self.version, int)
                or isinstance(self.version, bool) or self.version < 1):
            raise ValueError("metric_id and positive integer version are required")
        if not self.formula.strip() or not self.observation_window.strip() or not self.price_basis.strip():
            raise ValueError("formula, observation_window and price_basis are required")


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    finding_id: str
    category: str
    severity: str
    summary: str
    evidence: tuple[EvidenceReference, ...] = ()
    legacy_reason_code: str | None = None
    node_id: str | None = None
    node_version: int | None = None
    ast_path: str | None = None
    attributed: bool = False
    post_hoc: bool = False

    def __post_init__(self) -> None:
        if not self.finding_id.strip() or not self.category.strip() or not self.summary.strip():
            raise ValueError("finding_id, category and summary are required")
        node_fields = (self.node_id, self.node_version, self.ast_path)
        if self.node_version is not None and (
            not isinstance(self.node_version, int) or isinstance(self.node_version, bool) or self.node_version < 1
        ):
            raise ValueError("node_version must be a positive integer")
        if any(value is not None for value in node_fields) and not all(value is not None for value in node_fields):
            raise ValueError("node attribution requires node_id, node_version and ast_path together")
        if self.attributed and self.node_id is None:
            raise ValueError("attributed finding requires explicit node/AST attribution")
        if self.post_hoc and any(item.scope is EvidenceScope.AS_OF_DECISION for item in self.evidence):
            # A finding can cite both contemporaneous and later evidence, but the
            # scope must remain explicit on each reference; this flag means the
            # conclusion itself relies on a post-hoc observation.
            if not any(item.scope is EvidenceScope.POST_HOC for item in self.evidence):
                raise ValueError("post_hoc finding must cite at least one post_hoc evidence item")
        if self.attributed and not any(item.source_kind == "node_evaluation" for item in self.evidence):
            raise ValueError("node attribution requires a node_evaluation evidence reference")


@dataclass(frozen=True, slots=True)
class ReviewReport:
    report_id: str
    run_id: str
    snapshot_id: str
    strategy_version_refs: Mapping[str, Mapping[str, Any]]
    metric_definitions: tuple[ReviewMetricDefinition, ...]
    findings: tuple[ReviewFinding, ...]
    generated_at: str
    source: str = "automatic"
    metadata_json: str = "{}"

    def __post_init__(self) -> None:
        if not self.report_id.strip() or not self.run_id.strip() or not self.snapshot_id.strip():
            raise ValueError("report_id, run_id and snapshot_id are required")
        if not self.generated_at.strip():
            raise ValueError("generated_at is required")
        if self.source not in {"automatic", "manual", "legacy_import"}:
            raise ValueError("unsupported review report source")
        if not isinstance(self.metadata_json, str):
            raise ValueError("metadata_json must be a string")
