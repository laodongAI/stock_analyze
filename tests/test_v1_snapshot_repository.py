from __future__ import annotations

import sqlite3

import pandas as pd

from infrastructure.persistence.repositories.v1_snapshots import (
    SQLiteV1SnapshotRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE snapshot(
            name TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE selection_snapshot(
            snapshot_date TEXT NOT NULL, profile TEXT NOT NULL,
            capture_phase TEXT NOT NULL, captured_at TEXT NOT NULL,
            source_as_of TEXT, macro_json TEXT NOT NULL, weights_json TEXT NOT NULL,
            rows_json TEXT NOT NULL,
            UNIQUE(snapshot_date, profile, capture_phase)
        );
    """)
    return connection, SQLiteV1SnapshotRepository(lambda: connection)


def test_snapshot_repository_round_trips_dataframe_and_age():
    connection, repository = _repository()
    try:
        frame = pd.DataFrame({
            "code": ["123001", "123002"], "price": [101.2, 102.3],
            "date": pd.to_datetime(["2026-12-11", "2026-12-14"]),
        })
        repository.save_snapshot("bond_quotes", frame)
        loaded, updated_at = repository.load_snapshot("bond_quotes")
        assert updated_at
        assert loaded["code"].tolist() == ["123001", "123002"]
        assert pd.to_datetime(loaded["date"]).dt.strftime("%Y-%m-%d").tolist() == ["2026-12-11", "2026-12-14"]
        assert repository.snapshot_age("bond_quotes") is not None
        assert repository.load_snapshot("missing")[1] is None
        assert repository.snapshot_age("missing") is None
    finally:
        connection.close()


def test_selection_snapshot_repository_keeps_first_observation_and_filters():
    connection, repository = _repository()
    try:
        args = (
            "2026-12-14", "oversold", "post_close", "2026-12-14 15:05:00",
            "2026-12-14 15:00:00", {"regime": "bull"}, {"momentum": 0.5},
            [{"code": "123001", "score": 88.0}],
        )
        assert repository.save_selection_snapshot(*args) is True
        replacement = (*args[:4], "2026-12-14 15:01:00", *args[5:])
        assert repository.save_selection_snapshot(*replacement) is False

        rows = repository.list_selection_snapshots(
            start_date="2026-12-14", end_date="2026-12-14",
            profile="oversold", limit=10,
        )
        assert len(rows) == 1
        assert rows[0]["source_as_of"] == "2026-12-14 15:00:00"
        assert rows[0]["macro"] == {"regime": "bull"}
        assert rows[0]["rows"][0]["code"] == "123001"
        assert repository.list_selection_snapshots(profile="other") == []
    finally:
        connection.close()


def test_selection_snapshot_repository_rejects_invalid_capture_phase_and_empty_rows():
    connection, repository = _repository()
    try:
        base = (
            "2026-12-14", "oversold", "unknown", "2026-12-14 15:05:00",
            None, {}, {}, [{"code": "123001"}],
        )
        try:
            repository.save_selection_snapshot(*base)
        except ValueError:
            pass
        else:
            raise AssertionError("unsupported capture phase must be rejected")

        assert repository.save_selection_snapshot(
            "2026-12-14", "oversold", "intraday", "2026-12-14 10:00:00",
            None, {}, {}, [],
        ) is False
    finally:
        connection.close()



def test_snapshot_repository_handles_corrupt_payload_with_empty_result():
    connection, repository = _repository()
    try:
        connection.execute(
            "INSERT INTO snapshot VALUES(?,?,?)",
            ("corrupt", "{invalid", "2026-12-14T10:00:00"),
        )
        connection.commit()
        frame, updated_at = repository.load_snapshot("corrupt")
        assert frame.empty
        assert updated_at is None
    finally:
        connection.close()
