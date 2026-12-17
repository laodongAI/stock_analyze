from __future__ import annotations

from backend.strategy_v2.api.router import (
    compare_strategy_versions, create_strategy_asset, create_strategy_version,
    get_strategy_dependencies,
)


def _expression(threshold: float) -> dict:
    return {
        "type": "node",
        "node_id": "indicator.macd_hist.gt",
        "version": 1,
        "params": {"threshold": threshold},
    }


def test_asset_version_diff_and_dependency_graph_are_reconstructable(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(tmp_path / "strategy-v2.db"))
    created = create_strategy_asset({
        "name": "test buy strategy",
        "strategy_type": "buy",
        "description": "unit test",
        "expression": _expression(0.0),
        "metadata": {"authoring": "test"},
    })
    asset_id = created["asset"]["asset_id"]
    second = create_strategy_version(asset_id, {
        "expression": _expression(0.2),
        "metadata": {"authoring": "test"},
    })
    assert second["version"]["version"] == 2
    assert second["version"]["parent_version"] == 1
    diff = compare_strategy_versions(asset_id, 1, 2)
    assert diff["ok"] is True
    assert diff["same_content"] is False
    assert any(change["path"].endswith("threshold") for change in diff["changes"])
    graph = get_strategy_dependencies(asset_id, 2)
    assert graph["graph"]["nodes"] == [{"node_id": "indicator.macd_hist.gt", "version": 1}]
    assert "macd_hist" in graph["graph"]["features"]
