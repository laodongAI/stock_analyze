from __future__ import annotations

import sqlite3

from backend.strategy_v2.application.rs_native_ledger_mapping import (
    build_rs_native_ledger_mapping_plan,
)


def _make_v2(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE paper_accounts(account_id TEXT,name TEXT,cash REAL,frozen_cash REAL,created_at TEXT);
            CREATE TABLE paper_orders(
                order_id TEXT,account_id TEXT,run_id TEXT,snapshot_id TEXT,symbol TEXT,side TEXT,
                quantity INTEGER,remaining_quantity INTEGER,status TEXT,idempotency_key TEXT,
                signal_timestamp TEXT,strategy_version TEXT,limit_price REAL,fee_rate REAL,created_at TEXT
            );
            CREATE TABLE paper_fills(
                fill_id TEXT,order_id TEXT,timestamp TEXT,quantity INTEGER,price REAL,fee REAL,
                idempotency_key TEXT,execution_sequence INTEGER
            );
            CREATE TRIGGER paper_fills_no_update BEFORE UPDATE ON paper_fills
                BEGIN SELECT RAISE(ABORT,'immutable'); END;
            CREATE TRIGGER paper_fills_no_delete BEFORE DELETE ON paper_fills
                BEGIN SELECT RAISE(ABORT,'immutable'); END;
            CREATE TABLE paper_positions(
                account_id TEXT,symbol TEXT,quantity INTEGER,frozen_quantity INTEGER,average_price REAL
            );
            CREATE TABLE paper_ledger_events(
                event_id TEXT,account_id TEXT,event_type TEXT,reference_id TEXT,amount REAL,
                quantity INTEGER,idempotency_key TEXT,payload_json TEXT,created_at TEXT
            );
        """)


def test_rs_native_mapping_plan_reports_real_schema_gaps_without_writing(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_order(order_id TEXT PRIMARY KEY,code TEXT,side TEXT,quantity INTEGER,status TEXT,signal_at TEXT);
            CREATE TABLE rs_fill(
                fill_id TEXT PRIMARY KEY,trade_id TEXT,code TEXT,side TEXT,bar_at TEXT,
                price REAL,quantity INTEGER,fee REAL,detail_json TEXT
            );
            CREATE TABLE rs_position(position_id TEXT PRIMARY KEY,trade_id TEXT,code TEXT,quantity INTEGER,average_cost REAL);
            CREATE TABLE rs_trade(
                trade_id TEXT PRIMARY KEY,code TEXT,entry_at TEXT,exit_at TEXT,quantity INTEGER,pnl REAL
            );
        """)
        db.execute(
            "INSERT INTO rs_fill VALUES(?,?,?,?,?,?,?,?,?)",
            ("f1", "t1", "123001", "BUY", "2026-12-01 09:35:00", 100, 10, 0.5, "{}"),
        )
    _make_v2(target)

    before_source = source.read_bytes()
    before_target = target.read_bytes()
    result = build_rs_native_ledger_mapping_plan(source, target)

    assert result["writes_performed"] is False
    assert result["native_mapping_ready"] is False
    fill = next(item for item in result["mappings"] if item["source_table"] == "rs_fill")
    assert fill["status"] == "blocked_fill_order_link_unproven"
    assert result["fill_order_link_coverage"]["missing_order_reference"] == 1
    assert result["fifo_reconstruction"]["status"] == "available"
    assert source.read_bytes() == before_source
    assert target.read_bytes() == before_target


def test_rs_native_mapping_plan_marks_schema_candidate_but_not_semantic_acceptance(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_account(
                account_id TEXT,name TEXT,cash REAL,frozen_cash REAL,created_at TEXT
            );
            CREATE TABLE rs_order(
                order_id TEXT,account_id TEXT,run_id TEXT,snapshot_id TEXT,code TEXT,side TEXT,
                quantity INTEGER,filled_quantity INTEGER,remaining_quantity INTEGER,status TEXT,signal_at TEXT,
                created_at TEXT,strategy_id TEXT,version INTEGER,limit_price REAL,fee_rate REAL
            );
            CREATE TABLE rs_fill(fill_id TEXT,order_id TEXT,bar_at TEXT,quantity INTEGER,price REAL,fee REAL);
            CREATE TABLE rs_position(account_id TEXT,code TEXT,quantity INTEGER,average_cost REAL,as_of TEXT);
            CREATE TABLE rs_trade(trade_id TEXT,code TEXT,entry_at TEXT,exit_at TEXT,quantity INTEGER,pnl REAL);
        """)
    _make_v2(target)

    result = build_rs_native_ledger_mapping_plan(source, target)

    assert all(
        item["status"] == "schema_candidate_only"
        for item in result["mappings"] if item["target_table"] is not None
    )
    assert next(item for item in result["mappings"] if item["source_table"] == "rs_trade")[
        "status"
    ] == "archive_only_round_trip_record"
    assert result["schema_mapping_ready"] is True
    assert result["native_mapping_ready"] is False
    assert result["acceptance"] is False



def test_rs_native_mapping_plan_detects_missing_row_level_order_fill_provenance(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_account(account_id TEXT,name TEXT,cash REAL,frozen_cash REAL,created_at TEXT);
            CREATE TABLE rs_order(
                order_id TEXT,account_id TEXT,run_id TEXT,snapshot_id TEXT,code TEXT,side TEXT,
                quantity INTEGER,filled_quantity INTEGER,remaining_quantity INTEGER,status TEXT,signal_at TEXT,
                created_at TEXT,strategy_id TEXT,version INTEGER,limit_price REAL,fee_rate REAL
            );
            CREATE TABLE rs_fill(fill_id TEXT,order_id TEXT,bar_at TEXT,quantity INTEGER,price REAL,fee REAL);
            CREATE TABLE rs_position(account_id TEXT,code TEXT,quantity INTEGER,average_cost REAL,as_of TEXT);
        """)
        db.execute(
            "INSERT INTO rs_order VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("o1","a1",None,"s1","123001","BUY",10,0,10,"open","2026-12-01 09:30:00",
             "2026-12-01 09:30:00","strategy",1,100,0.001),
        )
    _make_v2(target)

    result = build_rs_native_ledger_mapping_plan(source, target)
    order = next(item for item in result["mappings"] if item["source_table"] == "rs_order")

    assert order["status"] == "blocked_required_source_values_missing"
    assert order["missing_source_values"]["run_id"] == 1
    assert result["native_mapping_ready"] is False



def test_rs_fill_detail_json_order_reference_is_verified_against_real_order_rows(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_order(order_id TEXT PRIMARY KEY);
            CREATE TABLE rs_fill(
                fill_id TEXT PRIMARY KEY,trade_id TEXT,code TEXT,side TEXT,bar_at TEXT,
                price REAL,quantity INTEGER,fee REAL,detail_json TEXT
            );
        """)
        db.execute("INSERT INTO rs_order VALUES('o1')")
        db.execute(
            "INSERT INTO rs_fill VALUES(?,?,?,?,?,?,?,?,?)",
            ("f1","t1","123001","BUY","2026-12-01 09:35:00",100,10,0.5,'{"order_id":"o1"}'),
        )
    _make_v2(target)

    result = build_rs_native_ledger_mapping_plan(source, target)

    assert result["fill_order_link_coverage"] == {
        "total": 1, "linked": 1, "missing_order_reference": 0,
        "unresolved_order_reference": 0,
        "link_source": "rs_fill.detail_json.order_id",
    }


def test_rs_fill_trade_id_is_never_mistaken_for_order_id(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_order(order_id TEXT PRIMARY KEY);
            CREATE TABLE rs_fill(
                fill_id TEXT PRIMARY KEY,trade_id TEXT,code TEXT,side TEXT,bar_at TEXT,
                price REAL,quantity INTEGER,fee REAL,detail_json TEXT
            );
        """)
        db.execute("INSERT INTO rs_order VALUES('t1')")
        db.execute(
            "INSERT INTO rs_fill VALUES(?,?,?,?,?,?,?,?,?)",
            ("f1","t1","123001","BUY","2026-12-01 09:35:00",100,10,0.5,"{}"),
        )
    _make_v2(target)

    result = build_rs_native_ledger_mapping_plan(source, target)

    assert result["fill_order_link_coverage"]["linked"] == 0
    assert result["fill_order_link_coverage"]["missing_order_reference"] == 1
    assert result["mappings"][2]["status"] == "blocked_fill_order_link_unproven"



def test_rs_native_mapping_plan_requires_immutable_sequenced_v2_fills_for_fifo(tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE rs_account(account_id TEXT,name TEXT,cash REAL,frozen_cash REAL,created_at TEXT);
            CREATE TABLE rs_order(
                order_id TEXT,account_id TEXT,run_id TEXT,snapshot_id TEXT,code TEXT,side TEXT,
                quantity INTEGER,filled_quantity INTEGER,remaining_quantity INTEGER,status TEXT,signal_at TEXT,
                created_at TEXT,strategy_id TEXT,version INTEGER,limit_price REAL,fee_rate REAL
            );
            CREATE TABLE rs_fill(fill_id TEXT,order_id TEXT,bar_at TEXT,quantity INTEGER,price REAL,fee REAL);
            CREATE TABLE rs_position(account_id TEXT,code TEXT,quantity INTEGER,average_cost REAL,as_of TEXT);
        """)
    _make_v2(target)

    result = build_rs_native_ledger_mapping_plan(source, target)

    assert result["fifo_reconstruction"]["status"] == "available"
    assert result["fifo_reconstruction"]["method"] == "rebuild_round_trips_from_immutable_fills"
    assert result["fifo_reconstruction"]["position_display_cost"] == "aggregate_average_price"


def test_closed_rs_audit_checks_each_trade_and_cash():
    from backend.strategy_v2.application.rs_native_ledger_mapping import audit_closed_rs
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE rs_account(strategy_id,version,source,cash,initial_cash);
        INSERT INTO rs_account VALUES ('s',1,'paper',1008,1000);
        CREATE TABLE rs_order(order_id,strategy_id,version,trade_id,code,side,quantity,filled,status);
        INSERT INTO rs_order VALUES ('a','s',1,'t','x','BUY',10,10,'filled'),
                                    ('b','s',1,'t','x','SELL',10,10,'filled');
        CREATE TABLE rs_fill(strategy_id,version,source,trade_id,code,side,quantity,price,fee,detail_json);
        INSERT INTO rs_fill VALUES ('s',1,'paper','t','x','BUY',10,100,1,'{"order_id":"a"}'),
                                   ('s',1,'paper','t','x','SELL',10,101,1,'{"order_id":"b"}');
        CREATE TABLE rs_trade(strategy_id,version,source,trade_id,code,quantity,entry_fee,exit_fee,pnl);
        INSERT INTO rs_trade VALUES ('s',1,'paper','t','x',10,1,1,8);
        CREATE TABLE rs_position(strategy_id,version,trade_id,code,quantity,status);
        INSERT INTO rs_position VALUES ('s',1,'t','x',0,'closed');
    """)
    assert audit_closed_rs(db)["status"] == "balanced"
    db.execute("UPDATE rs_account SET cash=cash+1")
    db.execute("UPDATE rs_trade SET pnl=pnl+1")
    assert set(audit_closed_rs(db)["errors"]) == {"cash", "trade"}
    db.execute("UPDATE rs_position SET status='open'")
    assert audit_closed_rs(db)["status"] == "not_closed"
    db.close()
