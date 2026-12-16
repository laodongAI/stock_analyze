from __future__ import annotations

import sqlite3

import pytest

from application.ports.selection_runs import SelectionRunRepository
from infrastructure.persistence.repositories.v1_strategy_selection import (
    SQLiteV1StrategySelectionRepository,
)


def _run(run_id, created_at, selected_count=2):
    return {
        "run_id": run_id, "combination_id": "combo-a",
        "combination_version": 1, "selection_strategy_id": "selection-a",
        "selection_version": 3, "as_of": "2026-12-14T15:00:00+08:00",
        "rule_version": "sha256-selection", "market_state": "bull",
        "candidate_count": 3, "excluded_count": 1,
        "selected_count": selected_count, "state": "ready", "reason": "",
        "created_at": created_at,
    }


def _items(codes):
    return [
        {
            "code": code, "name": f"转债{code}", "score": score,
            "score_parts": {"liquidity": score / 2},
            "reasons": reasons, "snapshot": {"price": 100 + score / 100},
            "excluded": excluded,
        }
        for code, score, excluded, reasons in codes
    ]


def test_v1_selection_repository_persists_run_items_history_and_rank_changes():
    connection = sqlite3.connect(":memory:")
    repository = SQLiteV1StrategySelectionRepository(lambda: connection)
    assert isinstance(repository, SelectionRunRepository)
    try:
        repository.ensure_schema()
        repository.ensure_schema()
        first_items = _items([
            ("123001", 90, False, ["量价强"]),
            ("123002", 80, False, ["正股联动"]),
            ("123003", 50, True, ["溢价率超限"]),
        ])
        first = repository.persist_run(
            _run("run-1", "2026-12-14T07:00:00+00:00"),
            first_items, first_items[:2],
        )
        assert first["current_ranks"] == {"123001": 1, "123002": 2}
        assert first["change_count"] == 2

        second_items = _items([
            ("123002", 95, False, ["量价强"]),
            ("123001", 85, False, ["回落"]),
            ("123003", 50, True, ["溢价率超限"]),
        ])
        second = repository.persist_run(
            _run("run-2", "2026-12-14T08:00:00+00:00"),
            second_items, second_items[:2],
        )
        assert second["previous_ranks"] == {"123001": 1, "123002": 2}
        assert second["current_ranks"] == {"123002": 1, "123001": 2}
        assert second["change_count"] == 2

        pool = repository.get_pool("combo-a", 1)
        assert pool["current"]["run_id"] == "run-2"
        assert pool["current"]["selected_count"] == 2
        assert [item["code"] for item in pool["current"]["selected_items"]] == [
            "123002", "123001",
        ]
        assert pool["current"]["excluded_items"][0]["reasons"] == ["溢价率超限"]
        assert len(pool["history"]) == 2
        assert [item["change_type"] for item in pool["changes"]] == [
            "rank_changed", "rank_changed",
        ]

        run, candidates = repository.get_run_for_review("combo-a", "run-2")
        assert run[0] == 1
        assert len(candidates) == 3
        assert candidates[0]["code"] == "123002"
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE strategy_combo_selection_item SET score=0 WHERE run_id='run-2' AND code='123002'"
            )
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "DELETE FROM strategy_combo_selection_run WHERE run_id='run-2'"
            )
        connection.rollback()
    finally:
        connection.close()


def test_v1_selection_repository_rolls_back_entire_run_on_duplicate_item():
    connection = sqlite3.connect(":memory:")
    repository = SQLiteV1StrategySelectionRepository(lambda: connection)
    try:
        items = _items([
            ("123001", 90, False, []),
            ("123001", 80, False, []),
        ])
        try:
            repository.persist_run(
                _run("run-failed", "2026-12-14T07:00:00+00:00"),
                items, items,
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("duplicate item must abort the run transaction")
        assert connection.execute(
            "SELECT COUNT(*) FROM strategy_combo_selection_run"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM strategy_combo_selection_item"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_v1_selection_repository_adds_legacy_missing_run_columns():
    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE strategy_combo_selection_run(
            run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL,
            selection_strategy_id TEXT NOT NULL, selection_version INTEGER NOT NULL,
            as_of TEXT NOT NULL, rule_version TEXT NOT NULL,
            candidate_count INTEGER NOT NULL DEFAULT 0,
            selected_count INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        )
    """)
    repository = SQLiteV1StrategySelectionRepository(lambda: connection)
    try:
        repository.ensure_schema()
        columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(strategy_combo_selection_run)"
            )
        }
        assert {"excluded_count", "market_state"} <= columns
    finally:
        connection.close()
