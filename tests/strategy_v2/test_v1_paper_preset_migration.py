from __future__ import annotations

import pytest

from stock_analysis import store
from stock_analysis.paper_strategy_presets import PRESETS
from backend.strategy_v2.application.v1_fusion_migration import (
    MigrationManifest, import_v1_fusion_versions_native,
)
from backend.strategy_v2.application.v1_paper_preset_migration import (
    import_paper_strategy_presets_native,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


@pytest.fixture
def migration_env(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy.db"))
    target = str(tmp_path / "strategy-v2.db")
    yield target
    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_materialized_preset_is_alias_and_unmaterialized_preset_gets_native_assets(migration_env):
    materialized, unmaterialized = PRESETS[0], PRESETS[1]
    store.save_fusion_strategy(
        materialized["strategy_id"], materialized["name"], materialized["description"],
        materialized["config"], materialized["execution"],
    )
    repo = SQLiteStrategyRepository(migration_env)
    suites = SQLiteSuiteRepository(migration_env)
    manifest = MigrationManifest(migration_env)

    fusion = import_v1_fusion_versions_native(repo, suites, manifest=manifest)
    assert fusion["migrated_count"] == 1

    migrated = import_paper_strategy_presets_native(repo, suites, manifest=manifest)
    assert migrated["source_count"] == len(PRESETS)
    assert migrated["deduplicated_count"] == 1
    assert migrated["imported_count"] == len(PRESETS) - 1

    alias = manifest.get("paper_strategy_presets", materialized["strategy_id"], 1)
    assert alias["status"] == "deduplicated_alias"
    assert alias["targets"]["alias_of"]["source_family"] == "fusion_strategy_version"
    assert alias["targets"]["alias_of"]["source_version"] == 1

    independent = manifest.get("paper_strategy_presets", unmaterialized["strategy_id"], 1)
    assert independent["status"] == "imported_blocked"
    assert set(independent["targets"]["assets"]) == {"selection", "buy", "sell", "risk"}
    suite = suites.get_version(independent["targets"]["suite_id"], independent["targets"]["suite_version"])
    assert set(suite["bindings"]) == {"selection", "buy", "sell", "risk"}
    assert len(repo.list_assets(limit=100)) == 4 * len(PRESETS)
    assert len(suites.list_suites(limit=100)) == len(PRESETS)

    repeated = import_paper_strategy_presets_native(repo, suites, manifest=manifest)
    assert repeated["deduplicated_count"] == 1
    assert repeated["imported_count"] == len(PRESETS) - 1
    assert len(repo.list_assets(limit=100)) == 4 * len(PRESETS)
    assert len(suites.list_suites(limit=100)) == len(PRESETS)
