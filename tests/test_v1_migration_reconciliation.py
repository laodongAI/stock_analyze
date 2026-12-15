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
