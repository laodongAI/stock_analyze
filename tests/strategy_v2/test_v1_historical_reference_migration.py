from __future__ import annotations

import json

from stock_analysis import store, strategy_set_store
from stock_analysis.strategy_set_presets import PRESETS
from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest
from backend.strategy_v2.application.v1_native_migration import import_v1_presets_native
from backend.strategy_v2.application.v1_historical_reference_migration import (
    HistoricalArchiveRepository, import_v1_historical_records,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


def test_history_archive_preserves_primary_keys_payloads_and_strategy_trade_edges(tmp_path, monkeypatch):
    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "legacy.db"))
    target = str(tmp_path / "strategy-v2.db")
    preset = PRESETS[0]
    strategy_set_store.save_version(preset, actor="history-test", reason="fixture")
    strategies = SQLiteStrategyRepository(target)
    suites = SQLiteSuiteRepository(target)
    manifest = MigrationManifest(target)
    import_v1_presets_native(strategies, suites, manifest=manifest)

    conn = store.connect()
    conn.execute("""INSERT INTO rs_event(
        event_id,day,source,strategy_id,version,code,event_type,side,stage,
        occurred_at,price,quantity,reason,detail_json
    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
    ("event-1","2026-12-01","paper",preset.strategy_id,1,"123001",
     "BUY_SIGNAL","BUY","probe","2026-12-01 09:45:00",120.5,10,"fixture","{}"))
    conn.execute("""INSERT INTO rs_trade(
        trade_id,source,strategy_id,version,code,entry_at,exit_at,entry_price,exit_price,
        quantity,pnl,ret,entry_fee,exit_fee,bars_held,peak_close,max_gain,
        exit_reason,entry_reason,stages_json,day
    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
    ("trade-1","paper",preset.strategy_id,1,"123001","2026-12-01 09:45:00",
     "2026-12-01 10:15:00",120.5,121.0,10,5.0,0.004,0.1,0.1,6,121.2,0.006,
     "take_profit","entry","[]","2026-12-01"))
    conn.execute("""INSERT INTO rs_fill(
        fill_id,source,strategy_id,version,trade_id,code,side,stage,signal_at,
        bar_at,bar_end,price,reference_price,quantity,fee,reason,detail_json,day
    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
    ("fill-1","paper",preset.strategy_id,1,"trade-1","123001","BUY","probe",
     "2026-12-01 09:40:00","2026-12-01 09:45:00","2026-12-01 09:50:00",
     120.5,120.4,10,0.1,"fixture","{}","2026-12-01"))
    conn.execute("""INSERT INTO selection_snapshot(
        snapshot_date,profile,capture_phase,captured_at,source_as_of,
        macro_json,weights_json,rows_json
    ) VALUES(?,?,?,?,?,?,?,?)""",
    ("2026-12-01","legacy-profile","post_close","2026-12-01 15:00:00",
     "2026-12-01 15:00:00","{}","{}",
     json.dumps([{"code":"123001","strategy_ref":{"strategy_id":preset.strategy_id,"version":1}}])))
    conn.execute("""INSERT INTO rs_backtest(run_id,created_at,bar_minutes,window_start,
        window_end,days,universe,results_json,note)
        VALUES(?,?,?,?,?,?,?,?,?)""",
    ("backtest-1","2026-12-01 16:00:00",5,"2026-11-01","2026-12-01",20,300,
     json.dumps({"experiments":[{"strategy_id":preset.strategy_id,"version":1}]}),
     "history provenance fixture"))
    conn.execute("""INSERT INTO selection_snapshot(
        snapshot_date,profile,capture_phase,captured_at,source_as_of,
        macro_json,weights_json,rows_json
    ) VALUES(?,?,?,?,?,?,?,?)""",
    ("2026-12-02","legacy-profile-without-ref","post_close","2026-12-02 15:00:00",
     "2026-12-02 15:00:00","{}","{}","[]"))
    conn.commit()

    first = import_v1_historical_records(target, manifest=manifest)
    assert first["table_counts"]["rs_event"] == 1
    assert first["table_counts"]["rs_trade"] == 1
    assert first["table_counts"]["rs_fill"] == 1
    assert first["table_counts"]["selection_snapshot"] == 2
    assert first["table_counts"]["rs_backtest"] == 1
    assert first["linked_reference_count"] >= 5
    assert first["unbound_record_count"] >= 1

    archive = HistoricalArchiveRepository(target)
    event = archive.database_path
    import sqlite3
    db = sqlite3.connect(event)
    row = db.execute("SELECT payload_json FROM v1_history_records WHERE source_table='rs_event'").fetchone()
    assert json.loads(row[0])["event_id"] == "event-1"
    edge = db.execute("SELECT COUNT(*) FROM v1_history_edges WHERE source_table='rs_fill' AND target_table='rs_trade'").fetchone()[0]
    assert edge == 1
    link = db.execute("SELECT status,target_suite_id,source_family,source_digest FROM v1_history_links WHERE source_table='rs_event'").fetchone()
    assert link[0] == "linked" and link[1]
    assert link[2] == "strategy_set_store" and link[3]
    payload_links = db.execute("""SELECT source_table,status,source_strategy_id,source_version
        FROM v1_history_links WHERE source_table IN ('rs_backtest','selection_snapshot')
        AND link_role LIKE 'payload:%' ORDER BY source_table""").fetchall()
    assert len(payload_links) == 2
    assert all(row[1] == "linked" and row[2] == preset.strategy_id and row[3] == 1
               for row in payload_links)
    db.close()

    second = import_v1_historical_records(target, manifest=manifest)
    assert second["source_record_count"] == first["source_record_count"]
    db = sqlite3.connect(target)
    count = db.execute("SELECT COUNT(*) FROM v1_history_records").fetchone()[0]
    db.close()
    assert count == first["source_record_count"]

    conn = getattr(store._local, "conn", None)
    if conn is not None:
        conn.close()
        delattr(store._local, "conn")


def test_malformed_history_json_is_reported_instead_of_silently_dropping_references():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _invalid_json_fields,
        _source_refs,
    )

    record = {
        "run_id": "broken-run",
        "results_json": '{"strategy_id":"valid","version":1',
        "note_json": "   ",
        "detail_json": '{"strategy_id":"other","version":2}',
    }
    assert _source_refs("rs_backtest", record) == [
        ("other", 2, "payload:detail_json"),
    ]
    assert _invalid_json_fields(record) == ["results_json"]


def test_historical_import_recovers_after_interruption_between_archive_and_link(tmp_path, monkeypatch):
    import sqlite3

    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    source_path = str(tmp_path / "interrupted-v1.db")
    target_path = str(tmp_path / "interrupted-v2.db")
    monkeypatch.setattr(store, "DB_PATH", source_path)
    strategy_set_store.ensure_schema()
    source = store.connect()
    source.execute(
        """INSERT INTO rs_event(
            event_id,day,source,strategy_id,version,event_type,occurred_at,reason
        ) VALUES(?,?,?,?,?,?,?,?)""",
        ("interrupted-event", "2026-12-01", "paper", "missing-source", 1,
         "BUY_SIGNAL", "2026-12-01 09:35:00", "restart fixture"),
    )
    source.commit()

    manifest = MigrationManifest(target_path)
    archive = HistoricalArchiveRepository(target_path)

    class InterruptOnce:
        def __init__(self, delegate):
            self.delegate = delegate
            self.interrupted = False
            self.database_path = delegate.database_path

        def put_record(self, *args):
            return self.delegate.put_record(*args)

        def put_link(self, *args, **kwargs):
            if not self.interrupted:
                self.interrupted = True
                raise RuntimeError("injected interruption after raw archive write")
            return self.delegate.put_link(*args, **kwargs)

        def put_edge(self, *args):
            return self.delegate.put_edge(*args)

    interrupted = InterruptOnce(archive)
    try:
        try:
            import_v1_historical_records(
                target_path, manifest=manifest, archive_repository=interrupted,
            )
        except RuntimeError as exc:
            assert "injected interruption" in str(exc)
        else:
            raise AssertionError("injected interruption should propagate")

        recovered = import_v1_historical_records(
            target_path, manifest=manifest, archive_repository=archive,
        )
        assert recovered["source_record_count"] >= 1
        assert recovered["unresolved_reference_count"] >= 1

        with sqlite3.connect(target_path) as destination:
            assert destination.execute(
                "SELECT COUNT(*) FROM v1_history_records "
                "WHERE source_table='rs_event' AND source_key LIKE '%interrupted-event%'"
            ).fetchone()[0] == 1
            assert destination.execute(
                "SELECT COUNT(*) FROM v1_history_links "
                "WHERE source_table='rs_event' AND source_key LIKE '%interrupted-event%'"
            ).fetchone()[0] == 1
    finally:
        connection = getattr(store._local, "conn", None)
        if connection is not None:
            connection.close()
            delattr(store._local, "conn")


def test_explicit_but_malformed_strategy_versions_are_not_treated_as_unbound():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _invalid_strategy_reference_fields,
        _source_refs,
    )

    assert _source_refs("rs_event", {"strategy_id": "s1", "version": "bad"}) == []
    assert _invalid_strategy_reference_fields(
        "rs_event", {"strategy_id": "s1", "version": "bad"}
    ) == ["version"]
    assert _invalid_strategy_reference_fields(
        "rs_event", {"strategy_id": "s1", "version": None}
    ) == ["version"]
    assert _invalid_strategy_reference_fields(
        "rs_iteration",
        {"strategy_id": "s1", "from_version": "bad", "to_version": 2},
    ) == ["from_version"]


def test_nested_strategy_reference_without_version_is_reported():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _invalid_strategy_reference_fields,
    )

    record = {
        "run_id": "run-1",
        "results_json": '{"experiments":[{"strategy_id":"s1"}]}',
    }
    assert _invalid_strategy_reference_fields("rs_backtest", record) == [
        "results_json.experiments[0]"
    ]


def test_dangling_trade_id_is_reported_and_blocks_historical_relationship_acceptance(
    tmp_path, monkeypatch,
):
    import sqlite3
    from backend.strategy_v2.application.v1_migration_runner import (
        _reconcile_historical_links,
    )

    old = getattr(store._local, "conn", None)
    if old is not None:
        old.close()
        delattr(store._local, "conn")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "dangling-v1.db"))
    strategy_set_store.ensure_schema()
    source = store.connect()
    source.execute(
        """INSERT INTO rs_fill(
            fill_id,source,strategy_id,version,trade_id,code,side,stage,
            signal_at,bar_at,bar_end,price,reference_price,quantity,fee,
            reason,detail_json,day
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("dangling-fill", "paper", "missing-strategy", 1, "missing-trade",
         "123001", "BUY", "probe", "2026-12-01 09:30:00",
         "2026-12-01 09:35:00", "2026-12-01 09:40:00",
         100.0, 100.0, 10, 0.1, "fixture", "{}", "2026-12-01"),
    )
    source.commit()

    history = import_v1_historical_records(
        str(tmp_path / "dangling-v2.db"),
    )
    result = next(row for row in history["results"] if row["source_table"] == "rs_fill")
    assert result["history_relationships"] == [{
        "field": "trade_id",
        "target_table": "rs_trade",
        "target_key": '{"trade_id":"missing-trade"}',
        "status": "unresolved_target",
    }]
    reconciliation = _reconcile_historical_links(history)
    assert reconciliation["unresolved_history_relationship_count"] == 1
    assert reconciliation["all_historical_relationships_resolved"] is False

    connection = getattr(store._local, "conn", None)
    if connection is not None:
        connection.close()
        delattr(store._local, "conn")



def test_rs_history_never_binds_to_a_different_family_on_strategy_id_collision():
    from backend.strategy_v2.application.v1_historical_reference_migration import (
        _resolve_strategy_targets,
    )

    class Manifest:
        entries = {
            "strategy_set_store": {
                "targets": {"suite_id": "rs-suite", "suite_version": 1},
                "status": "imported_blocked",
                "source_digest": "rs-digest",
            },
            "fusion_strategy_version": {
                "targets": {"suite_id": "fusion-suite", "suite_version": 7},
                "status": "imported_blocked",
                "source_digest": "fusion-digest",
            },
        }

        def get(self, family, strategy_id, version):
            return self.entries.get(family)

    targets, family, digest = _resolve_strategy_targets(
        Manifest(), "same-id", 1, "rs_event",
    )
    assert family == "strategy_set_store"
    assert digest == "rs-digest"
    assert targets["suite_id"] == "rs-suite"
