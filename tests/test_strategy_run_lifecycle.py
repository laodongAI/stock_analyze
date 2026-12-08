from __future__ import annotations

import sqlite3

import pytest

from stock_analysis import strategy_run_lifecycle as lifecycle


@pytest.fixture
def memory_store(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(lifecycle.store, "connect", lambda: conn)
    conn.executescript("""
    CREATE TABLE strategy_run_instance (
      run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
      combination_version INTEGER NOT NULL, state TEXT NOT NULL,
      selection_run_id TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE strategy_combo_selection_item (
      run_id TEXT NOT NULL, code TEXT NOT NULL, rank_order INTEGER NOT NULL,
      selected INTEGER NOT NULL
    );
    CREATE TABLE strategy_run_account (run_id TEXT PRIMARY KEY, initial_cash REAL NOT NULL);
    INSERT INTO strategy_run_account VALUES ('run-a',100000);
    INSERT INTO strategy_run_instance VALUES
      ('run-a','combo.a',1,'configured','sel-a','now','now');
    """)
    conn.executemany(
        "INSERT INTO strategy_combo_selection_item(run_id,code,rank_order,selected) VALUES(?,?,?,1)",
        [( "sel-a", f"110{i:03d}", i) for i in range(10)],
    )
    yield conn
    conn.close()


def test_prepare_freezes_exact_ten_selected_codes(memory_store):
    result = lifecycle.prepare_run("run-a")
    assert result["state"] == "prepared"
    assert result["ledger_ready"] is True
    from stock_analysis import strategy_run_ledger
    account = strategy_run_ledger.get_account("run-a")
    assert account["initial_cash"] == 100000
    assert [x["code"] for x in result["universe"]] == [f"110{i:03d}" for i in range(10)]
    # Mutating the source selection snapshot later cannot silently alter the run manifest.
    memory_store.execute("UPDATE strategy_combo_selection_item SET code='999999' WHERE run_id='sel-a' AND rank_order=0")
    assert lifecycle.get_universe("run-a")[0]["code"] == "110000"


def test_prepare_rejects_pool_not_exactly_ten(memory_store):
    memory_store.execute("DELETE FROM strategy_combo_selection_item WHERE run_id='sel-a' AND rank_order=9")
    with pytest.raises(ValueError, match="恰好10只"):
        lifecycle.prepare_run("run-a")


def test_stop_is_audited_and_terminal(memory_store):
    lifecycle.prepare_run("run-a")
    stopped = lifecycle.stop_run("run-a", actor="tester", reason="验收停止")
    assert stopped["state"] == "stopped"
    assert stopped["events"][-1]["to_state"] == "stopped"
    with pytest.raises(ValueError, match="不允许的运行状态迁移"):
        lifecycle.prepare_run("run-a")


def test_unknown_run_is_rejected(memory_store):
    with pytest.raises(KeyError, match="不存在"):
        lifecycle.get_run("missing")


def test_blocked_run_can_be_reprepared_after_gate_change(memory_store):
    lifecycle.prepare_run("run-a")
    # Exercise the audited blocked -> prepared transition without invoking the executor.
    lifecycle._transition("run-a", "blocked", "tester", "模拟启动门禁阻断",
                          {"blockers": ["executor unavailable"]})
    prepared = lifecycle.prepare_run("run-a", actor="tester")
    assert prepared["state"] == "prepared"
    assert len(prepared["universe"]) == 10
    assert [event["to_state"] for event in prepared["events"]] == ["prepared", "blocked", "prepared"]
