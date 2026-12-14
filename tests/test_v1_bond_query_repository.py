from __future__ import annotations

import sqlite3
from datetime import date

from infrastructure.persistence.repositories.v1_bond_queries import (
    SQLiteV1BondQueryRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE bond_profile(
            code TEXT PRIMARY KEY,name TEXT,status TEXT,listing_date TEXT,
            delist_date TEXT,expire_date TEXT,rating TEXT,issue_scale REAL,
            coupon_ir REAL,convert_price REAL,stock_code TEXT,stock_name TEXT,
            industry TEXT
        );
        CREATE TABLE universe(
            code TEXT PRIMARY KEY,name TEXT,convert_price REAL,stock_code TEXT,
            stock_name TEXT,industry TEXT
        );
        CREATE TABLE daily_bar(
            asset TEXT,code TEXT,date TEXT,open REAL,high REAL,low REAL,
            close REAL,volume REAL
        );
    """)
    connection.executemany(
        """INSERT INTO bond_profile
           (code,name,status,listing_date,rating,issue_scale,convert_price,stock_code,stock_name,industry)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        [
            ("123001", "转债甲", "active", "2020-01-01", "AA", 5.0, 10.0, "600001", "正股甲", "电子"),
            ("123002", "转债乙", "delisted", "2019-01-01", "A", 3.0, 9.0, "000001", "正股乙", "制造"),
        ],
    )
    connection.execute(
        "INSERT INTO universe(code,name,stock_code,stock_name,industry) VALUES(?,?,?,?,?)",
        ("123003", "转债丙", "600003", "正股丙", "医药"),
    )
    connection.executemany(
        "INSERT INTO daily_bar(asset,code,date,close) VALUES(?,?,?,?)",
        [
            ("bond", "123001", "2026-12-11", 100.0),
            ("bond", "123001", "2026-12-14", 101.0),
            ("bond", "123002", "2026-12-11", 99.0),
        ],
    )
    connection.commit()
    repository = SQLiteV1BondQueryRepository(
        connection_factory=lambda: connection,
        is_trading_day=lambda day: day.weekday() < 5,
        is_calendar_loaded=lambda: True,
        last_trading_day=lambda: date(2026, 12, 14),
        row_to_dict=lambda columns, row: dict(zip(columns, row)),
    )
    return connection, repository


def test_bond_profile_search_filters_status_and_stock_fields():
    connection, repository = _repository()
    try:
        result = repository.search_bond_profiles("600001", "active")
        assert result["total"] == 1
        assert result["rows"][0]["code"] == "123001"
        all_rows = repository.search_bond_profiles("", "all", page=1, page_size=10)
        assert {row["code"] for row in all_rows["rows"]} == {
            "123001", "123002", "123003",
        }
        try:
            repository.search_bond_profiles("", "invalid")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid status must be rejected")
    finally:
        connection.close()


def test_bond_daily_coverage_and_range_are_based_on_persisted_rows():
    connection, repository = _repository()
    try:
        summary = repository.bond_daily_coverage("active")
        assert summary["total"] == 2
        assert summary["covered"] == 1
        assert summary["fresh"] == 1
        detail = repository.bond_daily_coverage_range(
            "2026-12-11", "2026-12-14", "active", ["123001"],
        )
        assert detail["trading_days"] == 2
        assert detail["expected_bars"] == 2
        assert detail["actual_bars"] == 2
        assert detail["coverage_pct"] == 100.0
        assert detail["items"][0]["complete"] is True
    finally:
        connection.close()


def test_bond_daily_coverage_range_reports_unknown_and_missing_dates():
    connection, repository = _repository()
    try:
        detail = repository.bond_daily_coverage_range(
            "2026-12-11", "2026-12-14", "all", ["123001", "999999"],
        )
        assert detail["unknown_codes"] == ["999999"]
        assert detail["total"] == 1
        assert detail["items"][0]["missing_bars"] == 0
        try:
            repository.bond_daily_coverage_range(
                "2026-12-14", "2026-12-11",
            )
        except ValueError:
            pass
        else:
            raise AssertionError("reversed coverage range must be rejected")
    finally:
        connection.close()
