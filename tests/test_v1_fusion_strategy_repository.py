from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_fusion_strategies import (
    SQLiteV1FusionStrategyRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE fusion_strategy_version(
            strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
            name TEXT NOT NULL, description TEXT NOT NULL,
            config_json TEXT NOT NULL, execution_json TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(strategy_id,version)
        )
    """)
    return connection, SQLiteV1FusionStrategyRepository(lambda: connection)


def test_fusion_strategy_repository_keeps_immutable_versions_and_reads_latest():
    connection, repository = _repository()
    try:
        first = repository.save_fusion_strategy(
            "combo-a", "组合A", "初版", {"buy": {"macd": True}},
            {"risk": {"max_loss": 0.02}},
        )
        second = repository.save_fusion_strategy(
            "combo-a", "组合A", "调整版", {"buy": {"macd": False}},
            {"risk": {"max_loss": 0.015}},
        )
        assert first["version"] == 1
        assert second["version"] == 2
        latest = repository.get_fusion_strategy("combo-a")
        assert latest["version"] == 2
        assert latest["config"]["buy"]["macd"] is False
        historical = repository.get_fusion_strategy("combo-a", 1)
        assert historical["config"]["buy"]["macd"] is True
        assert [row["version"] for row in repository.list_fusion_strategy_versions()] == [2, 1]
        assert repository.list_fusion_strategies()[0]["version"] == 2
        assert repository.get_fusion_strategy("missing") is None
    finally:
        connection.close()


def test_fusion_strategy_repository_rejects_non_finite_json_values():
    connection, repository = _repository()
    try:
        try:
            repository.save_fusion_strategy(
                "combo-a", "组合A", "非法", {"score": float("nan")}, {},
            )
        except ValueError:
            pass
        else:
            raise AssertionError("NaN must not be persisted in strategy JSON")
        assert connection.execute(
            "SELECT COUNT(*) FROM fusion_strategy_version"
        ).fetchone()[0] == 0
    finally:
        connection.close()



def test_fusion_strategy_repository_degrades_corrupt_json_versions():
    connection, repository = _repository()
    try:
        connection.execute(
            """INSERT INTO fusion_strategy_version
               VALUES(?,?,?,?,?,?,?)""",
            ("broken", 1, "损坏配置", "", "{invalid", "{}", "t0"),
        )
        connection.commit()
        assert repository.list_fusion_strategies() == []
        assert repository.list_fusion_strategy_versions() == []
        try:
            repository.get_fusion_strategy("broken")
        except ValueError as exc:
            assert "JSON损坏" in str(exc)
        else:
            raise AssertionError("explicit corrupt version read must fail clearly")
    finally:
        connection.close()
