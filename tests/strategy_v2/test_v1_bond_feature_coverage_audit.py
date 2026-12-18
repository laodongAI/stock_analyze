from __future__ import annotations

import sqlite3

from backend.strategy_v2.infrastructure.v1_bond_feature_coverage_audit import (
    V1BondFeatureCoverageAuditor,
)


def test_read_only_audit_reports_premium_units_event_aliases_and_quote_coverage(tmp_path):
    path = tmp_path / "v1-coverage.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE market_tick(
              ts TEXT,code TEXT,price REAL,premium REAL,convert_value REAL,
              best_bid REAL,best_ask REAL);
            CREATE TABLE bond_profile_history(
              id INTEGER PRIMARY KEY,code TEXT,observed_at TEXT,profile_json TEXT);
            CREATE TABLE bond_profile_event_history(
              id INTEGER PRIMARY KEY,code TEXT,event_type TEXT,event_status TEXT,
              announced_date TEXT,effective_date TEXT,last_trade_date TEXT,
              redemption_date TEXT,observed_at TEXT);
            CREATE TABLE bond_announcements(
              bond_code TEXT,event_type TEXT,review_status TEXT);
        """)
        premium = (100.0 / 95.0 - 1.0) * 100.0
        db.executemany(
            "INSERT INTO market_tick VALUES(?,?,?,?,?,?,?)",
            [
                (f"2026-04-01T09:{30+i:02d}:00+08:00", "123001",
                 100.0, premium, 95.0, 99.9, 100.1)
                for i in range(5)
            ],
        )
        db.execute(
            "INSERT INTO bond_profile_history VALUES(1,?,?,?)",
            ("123001", "2026-04-01T09:00:00+08:00",
             '{"rating":"AA","expire_date":"2028-04-01"}'),
        )
        db.execute(
            "INSERT INTO bond_announcements VALUES(?,?,?)",
            ("123001", "resale", "pending"),
        )
        db.executemany(
            "INSERT INTO bond_profile_event_history VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (1, "123001", "call", "announced", "2026-03-30", "2026-04-02",
                 "2026-04-03", "2026-04-10", "2026-04-01T09:31:00+08:00"),
                (2, "123001", "put", "sellback_active", "2026-03-31", "2026-04-01",
                 "2026-04-05", None, "2026-04-01T09:32:00+08:00"),
            ],
        )

    report = V1BondFeatureCoverageAuditor(str(path)).audit(
        start="2026-04-01", end="2026-04-02", codes=["123001"],
    )
    assert report["read_only"] is True
    assert report["market_tick"]["rows"] == 5
    assert report["market_tick"]["two_sided_quotes"] == 5
    assert report["market_tick"]["valid_two_sided_quotes"] == 5
    assert report["market_tick"]["crossed_quotes"] == 0
    assert report["premium_rate"]["unit_inference"] == "percentage_point"
    assert report["premium_rate"]["sample_count"] == 5
    event_types = {item["event_type"] for item in report["bond_profile_event_history"]["event_type_status"]}
    assert event_types == {"call", "put"}
    assert report["bond_profile_history"]["rows_with_expire_date"] == 1
    assert report["bond_announcements"]["rows"] == 1


def test_read_only_audit_handles_absent_history_tables(tmp_path):
    path = tmp_path / "empty.sqlite"
    sqlite3.connect(path).close()
    report = V1BondFeatureCoverageAuditor(str(path)).audit()
    assert report["read_only"] is True
    assert report["tables"]["market_tick"] is False
    assert "market_tick" not in report
    assert "bond_profile_event_history" not in report



def test_event_history_audit_handles_sparse_schema_without_inventing_event_identity(tmp_path):
    path = tmp_path / "sparse-events.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE bond_profile_event_history(id INTEGER PRIMARY KEY,code TEXT,event_type TEXT,observed_at TEXT);
            INSERT INTO bond_profile_event_history VALUES(1,'123001','call','2026-04-01T09:00:00+08:00');
        """)
    event = V1BondFeatureCoverageAuditor(str(path)).audit()["bond_profile_event_history"]
    assert event["rows"] == 1
    assert event["event_identity"]["row_primary_key_columns"] == ["id"]
    assert event["event_identity"]["candidate_columns"] == []
    assert event["event_identity"]["stable_identity_status"] == "missing"
    assert event["event_identity"]["revision_chain_status"] == "not_proven"
