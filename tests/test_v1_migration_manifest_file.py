from __future__ import annotations

import json

import pytest

from backend.strategy_v2.application.serialization import content_hash
from scripts.migrate_v1_to_v2 import _validate_versioned_manifest


def _package(source_path, target_path, inventory):
    return {
        "manifest_schema_version": 1,
        "manifest_kind": "v1_strategy_migration_inventory",
        "source_database": {"path": str(source_path), "read_only": True},
        "target_database": {"path": str(target_path), "read_only_inventory": True, "must_remain_separate": True},
        "source_inventory_sha256": content_hash(inventory),
        "source_summary": {"fusion_versions": 1},
        "acceptance": {"execution_enabled": False},
    }


def test_versioned_manifest_is_bound_to_exact_read_only_source_snapshot(tmp_path):
    source = tmp_path / "store.db"
    source.write_bytes(b"source-placeholder")
    target = tmp_path / "strategy_v2.db"
    target.write_bytes(b"target-placeholder")
    manifest = tmp_path / "v1-strategy-manifest.json"
    inventory = {
        "fusion_strategy_version": {"records": [
            {"strategy_id": "s1", "version": 3, "source_digest": "sha256:one"},
        ]},
    }
    manifest.write_text(json.dumps(_package(source, target, inventory)), encoding="utf-8")

    verified = _validate_versioned_manifest(manifest, source.resolve(), target.resolve(), inventory)

    assert verified["verified_against_current_source"] is True
    assert verified["source_inventory_sha256"] == content_hash(inventory)


def test_versioned_manifest_rejects_changed_source_inventory(tmp_path):
    source = tmp_path / "store.db"
    source.write_bytes(b"source-placeholder")
    target = tmp_path / "strategy_v2.db"
    target.write_bytes(b"target-placeholder")
    manifest = tmp_path / "v1-strategy-manifest.json"
    manifest.write_text(json.dumps(_package(source, target, {"old": 1})), encoding="utf-8")

    with pytest.raises(ValueError, match="source inventory changed"):
        _validate_versioned_manifest(manifest, source.resolve(), target.resolve(), {"new": 2})


def test_versioned_manifest_rejects_different_source_database(tmp_path):
    source = tmp_path / "store.db"
    other = tmp_path / "other.db"
    source.write_bytes(b"source-placeholder")
    other.write_bytes(b"other-placeholder")
    target = tmp_path / "strategy_v2.db"
    target.write_bytes(b"target-placeholder")
    manifest = tmp_path / "v1-strategy-manifest.json"
    manifest.write_text(json.dumps(_package(other, target, {"same": True})), encoding="utf-8")

    with pytest.raises(ValueError, match="different V1 database"):
        _validate_versioned_manifest(manifest, source.resolve(), target.resolve(), {"same": True})
