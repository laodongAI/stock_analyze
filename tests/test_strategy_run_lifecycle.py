from __future__ import annotations

import sqlite3

import pytest

from stock_analysis import strategy_run_lifecycle as lifecycle


@pytest.fixture
def memory_store(monkeypatch):
    # 根因修复（测试数据未跟上实现新契约）：远端提交 edce6858/81dac299 给
    # prepare_run 新增了两组失败关闭校验——
    #   1) 运行实例绑定的组合版本必须存在于 strategy_definition_version，
    #      kind='combination'，且快照含 definition.refs.selection 精确选债引用；
    #   2) strategy_combo_selection_run 必须有与组合/版本一致、恰好10只、
    #      state='ready'、rule_version 等于所选债策略版本 digest 的选债快照表头。
    # 旧 fixture 未准备这些数据，导致 4 个用例报
    # “运行实例绑定的组合版本不存在，禁止准备”（含正则不匹配用例，其真实报错相同）。
    # 此处按新契约补齐表结构与记录，不改动实现语义。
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
    -- 选债快照表头：与 stock_analysis/strategy_selection.py 的正式 schema 保持一致，
    -- 供 prepare_run 的组合/版本绑定、10只、ready 与 digest 校验读取
    CREATE TABLE strategy_combo_selection_run (
      run_id TEXT PRIMARY KEY,
      combination_id TEXT NOT NULL,
      combination_version INTEGER NOT NULL,
      selection_strategy_id TEXT NOT NULL,
      selection_version INTEGER NOT NULL,
      as_of TEXT NOT NULL,
      rule_version TEXT NOT NULL,
      market_state TEXT NOT NULL DEFAULT 'unknown',
      candidate_count INTEGER NOT NULL DEFAULT 0,
      excluded_count INTEGER NOT NULL DEFAULT 0,
      selected_count INTEGER NOT NULL DEFAULT 0,
      state TEXT NOT NULL,
      reason TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL
    );
    INSERT INTO strategy_run_account VALUES ('run-a',100000);
    INSERT INTO strategy_run_instance VALUES
      ('run-a','combo.a',1,'configured','sel-a','now','now');
    -- 选债快照表头：恰好10只、ready，rule_version 与下方选债策略版本 digest 一致
    INSERT INTO strategy_combo_selection_run
      (run_id,combination_id,combination_version,selection_strategy_id,selection_version,
       as_of,rule_version,selected_count,state,created_at)
      VALUES ('sel-a','combo.a',1,'sel.strategy',1,'now','rule-digest-1',10,'ready','now');
    """)
    # 复用 strategy_repository.ensure_schema 在同一个内存连接上建策略定义/版本表，
    # 避免在测试里重复定义正式 schema（store.connect 已被 patch 到该连接）
    from stock_analysis import strategy_repository
    strategy_repository.ensure_schema()
    conn.executemany(
        """INSERT INTO strategy_definition
           (strategy_id,kind,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)""",
        [("combo.a", "combination", "combo-a", "", "now", "now"),
         ("sel.strategy", "selection", "sel-a", "", "now", "now")],
    )
    conn.executemany(
        """INSERT INTO strategy_definition_version
           (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
           VALUES(?,?,?,?,?,?,?)""",
        [
            # 组合版本：快照固定引用选债策略 sel.strategy v1（definition.refs.selection）
            ("combo.a", 1, "combination", "active",
             '{"definition":{"refs":{"selection":{"strategy_id":"sel.strategy","version":1}}}}',
             "combo-digest-1", "now"),
            # 选债策略版本：digest 必须等于选债快照 rule_version，且 lifecycle 非 disabled
            ("sel.strategy", 1, "selection", "active", '{"definition":{}}',
             "rule-digest-1", "now"),
        ],
    )
    conn.commit()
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
    # 根因修复（断言文案与新契约不符）：prepare_run 现在在入口先做状态守卫，
    # 终态 stopped 直接报“当前状态stopped不能准备运行”，不再进入 _transition
    # 的“不允许的运行状态迁移”分支；测试意图（停止后终态不可再准备）不变，仅对齐文案。
    with pytest.raises(ValueError, match="不能准备运行"):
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
