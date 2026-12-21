from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from backend.strategy_v2.application.candidate_universe_snapshot import (
    CandidateUniverseSnapshotBuilder,
)


STAMP = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)
TIMEFRAMES = ("5m", "15m", "30m", "60m")
ASSETS = ("bond", "stock", "index")


def _aligned(member, as_of):
    groups = {}
    for timeframe in TIMEFRAMES:
        members = {}
        for asset in ASSETS:
            values = {
                "macd_hist": 0.3 if asset != "bond" else -0.2,
                "close": 100.0,
                "volume_ratio_same_slot": 1.4,
                "support_distance_pct": 0.01,
                "resistance_distance_pct": 0.04,
                "risk_reward_to_resistance": 4.0,
                "volume_profile_support_distance_pct": 0.012,
                "volume_profile_resistance_distance_pct": 0.035,
                "support_touch_count": 2.0,
                "resistance_touch_count": 1.0,
            }
            validity = {key: True for key in values}
            members[asset] = SimpleNamespace(
                asset_type=asset, symbol="600001" if asset == "stock" else
                "399006" if asset == "index" else member["code"],
                timeframe=timeframe, as_of=as_of, bar_timestamp=as_of,
                source="test", source_revision="rev-1", price_basis="raw",
                closed_bar=True, values=values, feature_validity=validity,
                feature_fresh=dict(validity), feature_warmup_complete=dict(validity),
                feature_provenance={key: {"unit": "test"} for key in values},
            )
        groups[timeframe] = SimpleNamespace(
            alignment_status="exact", members=members,
        )
    return SimpleNamespace(as_of=as_of, groups=groups)


def _metadata(member, as_of):
    return {
        "amount": 20_000_000, "history_days": 100, "lifecycle_status": "ACTIVE",
        "premium_pct": 15.0, "is_redeem_announced": False,
        "redeem_days_remaining": 100, "avg_amount_5d": 30_000_000,
        "remaining_size": 500_000_000, "is_stock_st": False,
        "credit_rating": "AA", "delisting_risk": False, "is_suspended": False,
        "months_to_maturity": 24, "failed_repricing_consecutive_limit_down": 0,
    }


def _selection_contract():
    factors = [
        ("oversold_15m", 0.1), ("early_momentum_5m", 0.18),
        ("same_slot_volume_5m", 0.15), ("support_proximity_5m", 0.1),
        ("upside_space_5m", 0.1), ("reward_risk_5m", 0.15),
        ("volume_profile_support_proximity_5m", 0.08),
        ("volume_profile_resistance_space_5m", 0.09),
        ("support_touch_strength_5m", 0.03),
        ("resistance_touch_penalty_5m", 0.02),
    ]
    return {
        "target_count": 1, "min_count": 1, "max_count": 1,
        "filters": {"min_amount": 10_000_000, "min_hist_days": 5,
                    "min_price": 90, "max_price": 160, "max_premium": 50,
                    "require_stock_linkage": True},
        "hard_filters": {"enabled": True, "min_avg_amount_5d": 15_000_000,
                         "min_remaining_size": 100_000_000,
                         "max_redeem_days_remaining": 15},
        "score_factors": [{"factor": key, "weight": weight} for key, weight in factors],
        "required_factor_evidence": [key for key, _ in factors],
        "native_evaluator_ready": True,
        "parity": {"status": "proven"},
        "execution_gate": {"status": "approved"},
    }


def test_candidate_builder_is_deterministic_and_binds_one_market_snapshot():
    member = {"code": "123001", "name": "测试转债", "stock_code": "600001",
              "stock_name": "测试正股", "industry": "银行"}
    builder = CandidateUniverseSnapshotBuilder(
        feature_loader=_aligned, metadata_resolver=_metadata, top_n=1,
    )
    universe = {
        "snapshot_date": "2026-12-21", "captured_at": "2026-12-21T01:00:00+00:00",
        "snapshot_id": "universe-rev-1",
        "member_count": 1, "members": [member],
    }
    first = builder.build(
        universe_snapshot=universe, market_snapshot_id="market-1",
        as_of=STAMP, selection_contract=_selection_contract(),
    )
    second = builder.build(
        universe_snapshot=universe, market_snapshot_id="market-1",
        as_of=STAMP, selection_contract=_selection_contract(),
    )
    assert first["candidate_universe_snapshot_id"] == second["candidate_universe_snapshot_id"]
    assert first["candidates"][0]["market_snapshot_id"] == "market-1"
    assert first["entry_authorized"] is True
    assert first["candidates"][0]["stock_linkage"]["is_correlation"] is False


def test_candidate_builder_excludes_missing_stock_mapping_and_missing_metadata():
    members = [
        {"code": "123001", "stock_code": "", "name": "缺正股映射"},
        {"code": "123002", "stock_code": "600002", "name": "缺数据"},
    ]
    def metadata(member, as_of):
        if member["code"] == "123002":
            return {"amount": None, "history_days": 100, "lifecycle_status": "ACTIVE"}
        return _metadata(member, as_of)
    builder = CandidateUniverseSnapshotBuilder(
        feature_loader=_aligned, metadata_resolver=metadata, top_n=1,
    )
    result = builder.build(
        universe_snapshot={"snapshot_date": "2026-12-21", "captured_at": "2026-12-21T01:00:00+00:00",
                           "snapshot_id": "u1",
                           "member_count": 2, "members": members},
        market_snapshot_id="m1", as_of=STAMP,
        selection_contract=_selection_contract(),
    )
    assert result["entry_authorized"] is False
    assert result["excluded_count"] == 2
    assert "ASOF_STOCK_MAPPING_MISSING" in result["excluded"][0]["reasons"]


def test_candidate_builder_rejects_future_universe_snapshot():
    builder = CandidateUniverseSnapshotBuilder(
        feature_loader=_aligned, metadata_resolver=_metadata,
    )
    try:
        builder.build(
            universe_snapshot={"snapshot_date": "2026-12-22", "snapshot_id": "u1",
                               "member_count": 0, "members": []},
            market_snapshot_id="m1", as_of=STAMP,
            selection_contract=_selection_contract(),
        )
    except ValueError as exc:
        assert "not_exact_decision_date" in str(exc)
    else:
        raise AssertionError("future universe snapshot must be rejected")
