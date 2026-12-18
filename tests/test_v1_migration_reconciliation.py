from __future__ import annotations

from backend.strategy_v2.application.v1_migration_runner import (
    _reconcile_strategy_sources,
)


class FakeManifest:
    def __init__(self, entries):
        self.entries = entries

    def get(self, family, source_id, version):
        return self.entries.get((family, source_id, version))


def test_reconciliation_requires_every_source_manifest_and_exact_digest():
    source = {
        "fusion_strategy_version": {"records": [
            {"strategy_id": "fusion-a", "version": 2, "source_digest": "fusion-digest"},
        ]},
        "paper_strategy_presets": {"records": [
            {"strategy_id": "paper-a", "version": 1, "source_digest": "paper-digest"},
        ]},
        "strategy_lab": {"records": [
            {"strategy_id": "event-a", "version": 1, "source_digest": "event-digest"},
        ]},
        "strategy_set_store": {"records": [
            {"strategy_id": "set-a", "version": 3, "source_digest": "set-digest"},
        ]},
        "strategy_set_presets": {"builtin_presets": [
            {"strategy_id": "builtin-a", "version": 1, "source_digest": "builtin-digest"},
        ]},
        "legacy_typed_strategy": {"records": []},
    }
    entries = {
        ("fusion_strategy_version", "fusion-a", 2): {
            "source_digest": "fusion-digest", "status": "imported_blocked",
        },
        ("paper_strategy_presets", "paper-a", 1): {
            "source_digest": "stale-paper-digest", "status": "imported_blocked",
        },
        ("strategy_lab", "event-a", 1): {
            "source_digest": "event-digest", "status": "imported_blocked",
        },
        ("strategy_set_store", "set-a", 3): {
            "source_digest": "set-digest", "status": "imported_blocked",
        },
    }
    result = _reconcile_strategy_sources(source, FakeManifest(entries))
    assert result["expected"] == 5
    assert result["manifested"] == 3
    assert result["missing"] == [{
        "source_family": "strategy_set_presets",
        "source_id": "builtin-a",
        "source_version": 1,
    }]
    assert result["digest_mismatches"] == [{
        "source_family": "paper_strategy_presets",
        "source_id": "paper-a",
        "source_version": 1,
        "expected_source_digest": "paper-digest",
        "manifest_source_digest": "stale-paper-digest",
    }]


from backend.strategy_v2.application.v1_migration_runner import (
    _reconcile_historical_links,
)


def test_historical_link_reconciliation_reports_unresolved_and_unbound_records():
    history = {
        "results": [
            {
                "source_table": "rs_trade",
                "source_key": '{"trade_id":"t1"}',
                "strategy_links": [
                    {"role": "strategy_version", "strategy_id": "s1", "version": 2,
                     "source_family": "strategy_set_store", "status": "linked"},
                ],
            },
            {
                "source_table": "rs_backtest",
                "source_key": '{"run_id":"r2"}',
                "strategy_links": [
                    {"role": "payload:strategy", "strategy_id": "missing", "version": 9,
                     "source_family": "unresolved", "status": "unresolved_source_version"},
                ],
            },
            {
                "source_table": "rs_review",
                "source_key": '{"review_id":"v3"}',
                "strategy_links": [
                    {"role": "unbound_record", "status": "archived_unbound"},
                ],
            },
        ],
    }
    result = _reconcile_historical_links(history)
    assert result["linked_reference_count"] == 1
    assert result["unresolved_reference_count"] == 1
    assert result["unbound_record_count"] == 1
    assert result["all_explicit_references_linked"] is False
    assert result["unresolved_references"][0]["strategy_id"] == "missing"
    assert result["by_source_table"]["rs_trade"]["linked"] == 1



def test_historical_reference_resolves_strategy_lab_research_definition():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _resolve_strategy_targets,
    )

    class Manifest:
        def get(self, family, strategy_id, version):
            if (family, strategy_id, version) == ("strategy_lab", "daily_vol_breakout", 1):
                return {
                    "status": "imported_blocked",
                    "targets": {
                        "research_id": "research-1",
                        "research_kind": "trade",
                        "builder_id": "_build_daily_breakout",
                    },
                    "source_digest": "lab-digest",
                }
            return None

    targets, family, digest = _resolve_strategy_targets(
        Manifest(), "daily_vol_breakout", 1,
    )
    assert family == "strategy_lab"
    assert digest == "lab-digest"
    assert targets == {
        "research_id": "research-1",
        "research_kind": "trade",
        "builder_id": "_build_daily_breakout",
    }


def test_historical_reference_resolves_strategy_lab_event_research_definition():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _resolve_strategy_targets,
    )

    class Manifest:
        def get(self, family, strategy_id, version):
            if (family, strategy_id, version) == ("strategy_lab", "shadow_shrink", 1):
                return {
                    "status": "imported_blocked",
                    "targets": {
                        "research_id": "research-event-1",
                        "research_kind": "event",
                        "builder_id": "_event_shadow",
                        "builder_sha256": "event-builder-digest",
                    },
                    "source_digest": "event-lab-digest",
                }
            return None

    targets, family, digest = _resolve_strategy_targets(
        Manifest(), "shadow_shrink", 1,
    )
    assert family == "strategy_lab"
    assert digest == "event-lab-digest"
    assert targets == {
        "research_id": "research-event-1",
        "research_kind": "event",
        "builder_id": "_event_shadow",
        "builder_sha256": "event-builder-digest",
    }


def test_historical_reference_extraction_preserves_nested_json_and_iteration_versions():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _source_refs,
    )

    backtest_refs = _source_refs("rs_backtest", {
        "run_id": "run-1",
        "results_json": (
            '{"strategies":[{"strategy_id":"daily_vol_breakout","version":1},'
            '{"nested":{"strategy_id":"shadow_shrink","version":"1"}}]}'
        ),
    })
    assert backtest_refs == [
        ("daily_vol_breakout", 1, "payload:results_json.strategies[0]"),
        ("shadow_shrink", 1, "payload:results_json.strategies[1].nested"),
    ]

    iteration_refs = _source_refs("rs_iteration", {
        "iteration_id": "iteration-1",
        "strategy_id": "daily_vol_breakout",
        "from_version": 2,
        "to_version": 3,
        "attribution_json": '{"baseline":{"strategy_id":"shadow_shrink","version":1}}',
    })
    assert iteration_refs == [
        ("daily_vol_breakout", 2, "iteration_from_version"),
        ("daily_vol_breakout", 3, "iteration_to_version"),
        ("shadow_shrink", 1, "payload:attribution_json.baseline"),
    ]


def test_historical_link_reconciliation_blocks_malformed_json_payloads():
    result = _reconcile_historical_links({
        "results": [{
            "source_table": "rs_backtest",
            "source_key": '{"run_id":"broken"}',
            "strategy_links": [],
            "invalid_json_reference_fields": ["results_json"],
        }],
    })
    assert result["invalid_json_reference_field_count"] == 1
    assert result["invalid_json_reference_fields"] == [{
        "source_table": "rs_backtest",
        "source_key": '{"run_id":"broken"}',
        "columns": ["results_json"],
    }]
    assert result["all_explicit_references_linked"] is False



def test_historical_reference_resolves_archive_only_typed_strategy_without_native_asset():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _resolve_strategy_targets,
    )

    class Manifest:
        def get(self, family, strategy_id, version):
            if (family, strategy_id, version) == ("legacy_typed_strategy", "legacy-combo", 2):
                return {
                    "status": "archived_only_blocked",
                    "targets": {},
                    "source_digest": "legacy-digest",
                }
            return None

    targets, family, digest = _resolve_strategy_targets(
        Manifest(), "legacy-combo", 2, "strategy_definition_version",
    )
    assert targets == {"archive_only": True}
    assert family == "legacy_typed_strategy"
    assert digest == "legacy-digest"


def test_historical_link_reconciliation_counts_archive_only_links_as_resolved():
    result = _reconcile_historical_links({
        "results": [{
            "source_table": "rs_run_config",
            "source_key": '{"run_id":"run-archive-only"}',
            "strategy_links": [{
                "role": "strategy_version", "strategy_id": "legacy-combo",
                "version": 2, "source_family": "legacy_typed_strategy",
                "status": "archived_only_linked",
            }],
        }],
    })
    assert result["linked_reference_count"] == 1
    assert result["native_linked_reference_count"] == 0
    assert result["archived_only_reference_count"] == 1
    assert result["unresolved_reference_count"] == 0
    assert result["all_explicit_references_linked"] is True
