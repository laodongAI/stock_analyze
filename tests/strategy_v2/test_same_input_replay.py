from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

import backend.strategy_v2.application.same_input_replay as module


def _inputs():
    start = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    return {
        "market_snapshot": {"as_of": start.isoformat(), "prices": {"123001": 100.0}},
        "strategy_parameters": {"selection_version": 2, "buy_version": 3},
        "bars": [
            {"timestamp": (start + timedelta(minutes=5 * i)).isoformat(),
             "open": 100.0 + i, "high": 100.5 + i, "low": 99.5 + i,
             "close": 100.2 + i, "volume": 1200.0 + 10 * i}
            for i in range(2)
        ],
        "execution_parameters": {"fee_rate": 0.0005, "slippage_bps": 5},
        "trade_inputs": {"starting_cash": 100000},
        "event_inputs": {"events": []},
        "review_settings": {"mfe_mae": True},
        "binding": {"snapshot_id": "approved-suite-snapshot"},
        "market_snapshot_id": "market-snapshot-1",
        "bar_components": [
            {"selection": {"suite_snapshot_id": "approved-suite-snapshot", "bar": i}}
            for i in range(2)
        ],
        "replay_scope": {
            "code": "123001", "timeframe": "5m",
            "start": start.isoformat(),
            "end": (start + timedelta(minutes=10)).isoformat(),
        },
        "feature_specs": {
            "macd_hist": {"semantic_version": "1.0.0", "implementation_version": "v2-indicators-2",
                          "unit": "price", "warmup_bars": 35},
        },
        "node_contracts": {
            "indicator.macd_hist.gt@1": {"contract_hash": "a" * 64},
        },
        "provider_capabilities": {
            "provider_id": "v1_sqlite_read_only", "capability_revision": "1",
            "history_timeframes": ["5m", "15m", "30m", "1d"],
        },
        "cross_asset_alignment": {
            "alignment_id": "b" * 64, "timeframe": "5m",
            "policy": "exact_completed_bar_no_forward_fill",
        },
        "runtime_versions": {
            "indicator_service": "v2-indicators-2",
            "strategy_engine": "v2-unified-runtime-1",
        },
    }


def _runner_result(inputs):
    fingerprint = module.build_replay_fingerprint(**{
        key: inputs[key] for key in (
            "market_snapshot", "strategy_parameters", "bars", "execution_parameters",
            "trade_inputs", "event_inputs", "review_settings", "binding",
            "bar_components", "replay_scope", "feature_specs", "node_contracts",
            "provider_capabilities", "cross_asset_alignment", "runtime_versions",
        )
    })
    return {
        "input_fingerprint": fingerprint,
        "bar_components": [
            {"selection": {"suite_snapshot_id": "approved-suite-snapshot",
                           "snapshot_id": "market-snapshot-1", "bar": i}}
            for i in range(2)
        ],
        "order_events": [{
            "order_key": "order-1", "event_sequence": 0, "side": "BUY",
            "event": "created", "filled_quantity": 0, "remaining_quantity": 10,
        }],
        "fills": [{"event_key": "order-1", "quantity": 10, "price": 100, "fee": 0.5}],
        "economic_ledger": {
            "cash": 99000, "position_quantity": 10, "market_value": 1000,
            "total_fees": 0.5, "net_asset_value": 99999.5, "total_pnl": -0.5,
        },
        "review": {"closed_trades": 0, "open_positions": 1},
    }


def test_same_input_replay_runs_both_engines_with_identical_frozen_input(monkeypatch):
    captured = []

    def parity(case):
        captured.append(case)
        return {"status": "parity", "accepted": True, "bar_count": len(case["bars"])}

    monkeypatch.setattr(module, "run_full_replay_parity", parity)
    seen = []

    def runner(label):
        def execute(inputs):
            seen.append((label, module.sha256(inputs)))
            return _runner_result(inputs)
        return execute

    inputs = _inputs()
    result = module.SameInputReplayService(
        v1_runner=runner("v1"), v2_runner=runner("v2"),
    ).run(inputs)

    assert result["status"] == "parity"
    assert seen[0][1] == seen[1][1]
    assert captured[0]["input_fingerprint"]["bar_sequence_hash"] == (
        module.build_replay_fingerprint(**{
            key: inputs[key] for key in (
                "market_snapshot", "strategy_parameters", "bars", "execution_parameters",
                "trade_inputs", "event_inputs", "review_settings", "binding",
                "bar_components", "replay_scope", "feature_specs", "node_contracts",
            "provider_capabilities", "cross_asset_alignment", "runtime_versions",
            )
        })["bar_sequence_hash"]
    )
    assert all("components" in bar for bar in captured[0]["bars"])


def test_same_input_replay_rejects_runner_fingerprint_mismatch(monkeypatch):
    def runner(inputs):
        result = _runner_result(inputs)
        result["input_fingerprint"]["market_snapshot_hash"] = "0" * 64
        return result

    service = module.SameInputReplayService(v1_runner=runner, v2_runner=runner)
    with pytest.raises(ValueError, match="V1 runner did not attest"):
        service.run(_inputs())


def test_same_input_replay_requires_a_component_case_for_every_bar():
    def runner(inputs):
        return _runner_result(inputs)

    inputs = _inputs()
    inputs["bar_components"] = inputs["bar_components"][:1]
    service = module.SameInputReplayService(v1_runner=runner, v2_runner=runner)
    with pytest.raises(ValueError, match="one decision component case per Bar"):
        service.run(inputs)


def test_fusion_paper_collector_exports_order_lifecycle_and_partial_fills():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE fusion_paper_order (
            order_id TEXT PRIMARY KEY, strategy_id TEXT, strategy_version INTEGER,
            code TEXT, side TEXT, signal_at TEXT, expires_at TEXT,
            requested_quantity INTEGER, filled_quantity INTEGER, status TEXT, position_id TEXT
        );
        CREATE TABLE fusion_paper_order_event (
            event_id TEXT, order_id TEXT, event_type TEXT, occurred_at TEXT, status TEXT,
            requested_quantity INTEGER, filled_quantity INTEGER, remaining_quantity INTEGER,
            reason TEXT, payload_json TEXT
        );
        CREATE TABLE fusion_paper_fill (
            fill_id TEXT, order_id TEXT, bar_at TEXT, price REAL, quantity INTEGER,
            fee REAL, slippage REAL
        );
        CREATE TABLE fusion_paper_no_fill (
            no_fill_id TEXT, order_id TEXT, bar_at TEXT, reason TEXT
        );
        CREATE TABLE fusion_paper_event (
            event_id TEXT,event_type TEXT,code TEXT,strategy_id TEXT,strategy_version INTEGER,
            occurred_at TEXT,market_regime TEXT,signal_score REAL,price REAL,quantity INTEGER,
            amount REAL,pnl REAL,reason TEXT,payload_json TEXT
        );
        CREATE TABLE fusion_paper_position (
            position_id TEXT, code TEXT, entry_at TEXT, entry_price REAL, quantity INTEGER,
            entry_fee REAL, status TEXT, exit_at TEXT, exit_price REAL, exit_fee REAL,
            realized_pnl REAL, exit_quantity INTEGER
        );
    """)
    start = "2026-12-15T09:30:00+08:00"
    conn.execute(
        "INSERT INTO fusion_paper_order VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("o1", "strategy-a", 1, "123001", "BUY", start, "2026-12-15T10:00:00+08:00",
         100, 100, "filled", "p1"),
    )
    conn.executemany(
        "INSERT INTO fusion_paper_order_event VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            ("e1", "o1", "created", start, "pending", 100, 0, 100, "", "{}"),
            ("e2", "o1", "partial", "2026-12-15T09:35:00+08:00", "partial", 100, 40, 60, "", "{}"),
            ("e3", "o1", "filled", "2026-12-15T09:40:00+08:00", "filled", 100, 100, 0, "", "{}"),
        ],
    )
    conn.executemany(
        "INSERT INTO fusion_paper_fill VALUES (?,?,?,?,?,?,?)",
        [
            ("f1", "o1", "2026-12-15T09:35:00+08:00", 100, 40, 2, 0.1),
            ("f2", "o1", "2026-12-15T09:40:00+08:00", 101, 60, 3, 0.1),
        ],
    )
    conn.execute(
        "INSERT INTO fusion_paper_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("d1", "signal", "123001", "strategy-a", 1, start, "bull", 0.8, 100, 100, 10000, None, "buy signal", "{}"),
    )
    conn.execute(
        "INSERT INTO fusion_paper_position VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("p1", "123001", start, 100.6, 100, 5, "open", None, None, 0, 0, 0),
    )
    start_dt = datetime.fromisoformat(start)
    collector = module.FusionPaperReplayEvidenceCollector(lambda: conn)
    result = collector.collect(
        start=start_dt, end=datetime.fromisoformat("2026-12-15T09:37:00+08:00"),
        strategy_id="strategy-a", strategy_version=1,
    )

    assert result["coverage"]["order_count"] == 1
    assert result["coverage"]["event_count"] == 2
    assert result["coverage"]["fill_count"] == 1
    assert result["coverage"]["all_order_fill_totals_match_as_of_end"] is True
    assert result["fills"][0]["event_key"] == result["order_events"][0]["order_key"]
    assert len(result["decision_events"]) == 1
    assert result["decision_events"][0]["payload"] == {}
    assert [item["quantity"] for item in result["fills"]] == [40]
    assert [item["event_sequence"] for item in result["order_events"]] == [0, 1]
    assert result["order_snapshot_scope"] == "current_persisted_state_not_point_in_time"



def test_manual_paper_capture_marks_missing_historical_lifecycle_as_unproven():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE fusion_manual_order (
            order_id TEXT,account_id TEXT,code TEXT,side TEXT,order_type TEXT,limit_price REAL,
            requested_quantity INTEGER,filled_quantity INTEGER,reserved_cash REAL,reserved_quantity INTEGER,
            stop_price REAL,risk_amount REAL,risk_pct REAL,status TEXT,signal_at TEXT,expires_at TEXT,reason TEXT
        );
        CREATE TABLE fusion_manual_fill (
            fill_id TEXT,order_id TEXT,bar_at TEXT,price REAL,quantity INTEGER,fee REAL,slippage REAL,created_at TEXT
        );
        CREATE TABLE fusion_manual_stop (
            stop_id TEXT,parent_order_id TEXT,account_id TEXT,code TEXT
        );
        CREATE TABLE fusion_manual_stop_fill (
            fill_id TEXT,stop_id TEXT,bar_at TEXT,price REAL,quantity INTEGER,fee REAL,slippage REAL,created_at TEXT
        );
        CREATE TABLE fusion_manual_account (
            account_id TEXT,initial_cash REAL,available_cash REAL,frozen_cash REAL,realized_pnl REAL,status TEXT
        );
        CREATE TABLE fusion_manual_position (
            position_id TEXT,account_id TEXT,code TEXT,quantity INTEGER,average_cost REAL,entry_fee REAL,
            last_price REAL,realized_pnl REAL,opened_at TEXT,updated_at TEXT
        );
    """)
    start = "2026-12-15T09:30:00+08:00"
    conn.execute(
        "INSERT INTO fusion_manual_order VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("m1", "a1", "123001", "BUY", "LIMIT", 100, 10, 10, 0, 0,
         98, 20, 0.02, "filled", start, "2026-12-15T10:00:00+08:00", "manual buy"),
    )
    conn.execute(
        "INSERT INTO fusion_manual_fill VALUES (?,?,?,?,?,?,?,?)",
        ("mf1", "m1", "2026-12-15T09:35:00+08:00", 100, 10, 0.5, 0.1, start),
    )
    conn.execute(
        "INSERT INTO fusion_manual_account VALUES (?,?,?,?,?,?)",
        ("a1", 100000, 99000, 0, 0, "active"),
    )
    conn.execute(
        "INSERT INTO fusion_manual_position VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("mp1", "a1", "123001", 10, 100, 0.5, 100, 0, start, start),
    )
    result = module.FusionPaperReplayEvidenceCollector(lambda: conn).collect_manual(
        start=datetime.fromisoformat(start),
        end=datetime.fromisoformat("2026-12-15T11:00:00+08:00"),
        account_id="a1",
    )

    assert result["coverage"]["order_count"] == 1
    assert result["coverage"]["fill_count"] == 1
    assert result["coverage"]["all_order_fill_totals_match_as_of_end"] is True
    assert result["coverage"]["historical_lifecycle_complete"] is False
    assert result["lifecycle_events"] == []



def test_manual_paper_capture_exports_append_only_order_events():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE fusion_manual_order (
            order_id TEXT,account_id TEXT,code TEXT,side TEXT,order_type TEXT,limit_price REAL,
            requested_quantity INTEGER,filled_quantity INTEGER,reserved_cash REAL,reserved_quantity INTEGER,
            stop_price REAL,risk_amount REAL,risk_pct REAL,status TEXT,signal_at TEXT,expires_at TEXT,reason TEXT
        );
        CREATE TABLE fusion_manual_fill (
            fill_id TEXT,order_id TEXT,bar_at TEXT,price REAL,quantity INTEGER,fee REAL,slippage REAL,created_at TEXT
        );
        CREATE TABLE fusion_manual_stop (
            stop_id TEXT,parent_order_id TEXT,account_id TEXT,code TEXT
        );
        CREATE TABLE fusion_manual_stop_fill (
            fill_id TEXT,stop_id TEXT,bar_at TEXT,price REAL,quantity INTEGER,fee REAL,slippage REAL,created_at TEXT
        );
        CREATE TABLE fusion_manual_account (
            account_id TEXT,initial_cash REAL,available_cash REAL,frozen_cash REAL,realized_pnl REAL,status TEXT
        );
        CREATE TABLE fusion_manual_position (
            position_id TEXT,account_id TEXT,code TEXT,quantity INTEGER,average_cost REAL,entry_fee REAL,
            last_price REAL,realized_pnl REAL,opened_at TEXT,updated_at TEXT
        );
        CREATE TABLE fusion_manual_order_event (
            event_id TEXT,order_id TEXT,event_type TEXT,occurred_at TEXT,status TEXT,
            requested_quantity INTEGER,filled_quantity INTEGER,remaining_quantity INTEGER,reason TEXT,payload_json TEXT
        );
        CREATE TABLE fusion_manual_stop_event (
            event_id TEXT,stop_id TEXT,event_type TEXT,occurred_at TEXT,payload_json TEXT
        );
    """)
    start = "2026-12-15T01:30:00+00:00"
    end = "2026-12-15T03:00:00+00:00"
    conn.execute(
        "INSERT INTO fusion_manual_order VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("m2", "a2", "123001", "BUY", "LIMIT", 100, 10, 10, 0, 0,
         98, 20, 0.02, "filled", start, end, "manual buy"),
    )
    conn.execute(
        "INSERT INTO fusion_manual_fill VALUES (?,?,?,?,?,?,?,?)",
        ("mf2", "m2", "2026-12-15T01:35:00+00:00", 100, 10, 0.5, 0.1, start),
    )
    conn.executemany(
        "INSERT INTO fusion_manual_order_event VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            ("me1", "m2", "created", start, "pending", 10, 0, 10, "", "{}"),
            ("me2", "m2", "fill", "2026-12-15T01:35:00+00:00", "filled", 10, 10, 0, "", "{}"),
        ],
    )
    conn.execute(
        "INSERT INTO fusion_manual_account VALUES (?,?,?,?,?,?)",
        ("a2", 100000, 99000, 0, 0, "active"),
    )
    result = module.FusionPaperReplayEvidenceCollector(lambda: conn).collect_manual(
        start=datetime.fromisoformat(start), end=datetime.fromisoformat(end), account_id="a2",
    )

    assert result["coverage"]["historical_lifecycle_complete"] is True
    assert [event["event"] for event in result["lifecycle_events"]] == ["created", "fill"]
    assert result["fills"][0]["event_key"] == result["lifecycle_events"][0]["order_key"]
    assert result["lifecycle_events"][-1]["remaining_quantity"] == 0



def test_manual_order_event_writer_preserves_monotonic_quantities():
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE fusion_manual_order_event (
            event_id TEXT PRIMARY KEY,order_id TEXT,event_type TEXT,occurred_at TEXT,status TEXT,
            requested_quantity INTEGER,filled_quantity INTEGER,remaining_quantity INTEGER,
            reason TEXT,payload_json TEXT
        )
    """)
    module_event_writer = __import__(
        "backend.infrastructure.repositories.manual_paper_ledger",
        fromlist=["ManualPaperLedgerRepository"],
    ).ManualPaperLedgerRepository._record_order_event
    module_event_writer(conn, "o-1", "created", "2026-12-15T01:30:00+00:00", "pending", 100, 0)
    module_event_writer(conn, "o-1", "fill", "2026-12-15T01:35:00+00:00", "partial", 100, 40)
    module_event_writer(conn, "o-1", "fill", "2026-12-15T01:40:00+00:00", "filled", 100, 100)
    rows = conn.execute(
        "SELECT status,requested_quantity,filled_quantity,remaining_quantity "
        "FROM fusion_manual_order_event ORDER BY occurred_at"
    ).fetchall()

    assert rows == [
        ("pending", 100, 0, 100),
        ("partial", 100, 40, 60),
        ("filled", 100, 100, 0),
    ]
    with pytest.raises(ValueError, match="do not reconcile"):
        module_event_writer(conn, "o-1", "bad", "2026-12-15T01:45:00+00:00", "partial", 100, 101)



def test_same_input_service_attaches_persisted_fusion_and_manual_evidence(monkeypatch):
    captured = []

    def parity(case):
        captured.append(case)
        return {"status": "not_proven", "accepted": False}

    monkeypatch.setattr(module, "run_full_replay_parity", parity)

    class Collector:
        def collect(self, **kwargs):
            return {
                "order_events": [{"order_key": "persisted-order"}],
                "fills": [{"event_key": "persisted-order", "quantity": 10,
                           "effective_price": 100, "fee": 0.5}],
                "decision_events": [{"event_type": "entry"}],
            }

        def collect_manual(self, **kwargs):
            return {"lifecycle_events": [{"order_key": "manual-order"}]}

    def runner(inputs):
        result = _runner_result(inputs)
        result["order_events"] = []
        result["fills"] = []
        result["fifo_reconstruction"] = {
            "method": "FIFO", "run_id": "replay-run",
            "snapshot_id": "approved-suite-snapshot", "timeframe": "5m",
            "closed_trade_lots": [], "open_lots": [],
            "summary": {
                "buy_quantity": 0, "sell_quantity": 0, "closed_quantity": 0,
                "open_quantity": 0, "closed_trade_lots": 0, "open_lots": 0,
            },
        }
        return result

    inputs = _inputs()
    inputs["replay_scope"].update({
        "strategy_id": "strategy-a", "strategy_version": 1, "account_id": "account-a",
    })
    result = module.SameInputReplayService(
        v1_runner=runner, v2_runner=runner, evidence_collector=Collector(),
    ).run(inputs)

    assert result["captured_evidence"]["fusion_paper"]["decision_events"][0]["event_type"] == "entry"
    assert result["captured_evidence"]["manual_paper"]["lifecycle_events"][0]["order_key"] == "manual-order"
    assert captured[0]["v1_order_events"][0]["order_key"] == "persisted-order"
    assert captured[0]["v1_fills"][0]["event_key"] == "persisted-order"
    assert captured[0]["v2_fifo_reconstruction"]["method"] == "FIFO"



def test_fusion_paper_order_event_stream_is_database_immutable():
    from backend.infrastructure.repositories.fusion_paper_ledger import SCHEMA

    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute(
        """INSERT INTO fusion_paper_order
           (order_id,strategy_id,strategy_version,code,market_regime,variant_key,
            signal_at,expires_at,requested_quantity,filled_quantity,status,position_id,
            signal_key,side,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("immutable-o", "strategy-a", 1, "123001", "bull", "base",
         "2026-12-15T01:30:00+00:00", "2026-12-15T02:00:00+00:00",
         100, 0, "pending", None, "signal-1", "BUY",
         "2026-12-15T01:30:00+00:00", "2026-12-15T01:30:00+00:00"),
    )
    conn.execute(
        """INSERT INTO fusion_paper_order_event
           (event_id,order_id,event_type,occurred_at,status,requested_quantity,
            filled_quantity,remaining_quantity,reason,payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        ("event-1", "immutable-o", "created", "2026-12-15T01:30:00+00:00",
         "pending", 100, 0, 100, "", "{}"),
    )

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE fusion_paper_order_event SET status='filled' WHERE event_id='event-1'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM fusion_paper_order_event WHERE event_id='event-1'")



def test_read_only_evidence_connection_factory_never_opens_a_writable_store(tmp_path):
    database = tmp_path / "evidence.db"
    with sqlite3.connect(database) as writer:
        writer.execute("CREATE TABLE evidence(value TEXT)")
        writer.execute("INSERT INTO evidence VALUES ('kept')")
    factory = module.read_only_sqlite_connection_factory(database)
    first = factory()
    second = factory()
    try:
        assert first.execute("SELECT value FROM evidence").fetchone()[0] == "kept"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            first.execute("INSERT INTO evidence VALUES ('blocked')")
        assert first is not second
    finally:
        first.close()
        second.close()



def test_same_input_replay_allows_explicit_empty_node_manifest_for_feature_only_ast(monkeypatch):
    # Inspect the frozen case passed to the comparator, independently of trade evidence.
    monkeypatch.setattr(module, "run_full_replay_parity", lambda case: case)
    inputs = _inputs()
    inputs["node_contracts"] = {}
    service = module.SameInputReplayService(v1_runner=_runner_result, v2_runner=_runner_result)
    result = service.run(inputs)
    assert result["input_fingerprint"]["fingerprint_schema_version"] == 2
    assert result["input_fingerprint"]["node_contract_manifest_hash"] == module.sha256({})
