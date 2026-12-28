from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
import pytest

from api.auth.auth import set_auth_cookie
from api.v1.routers.risk import bp
from app.dependencies import get_risk_advisor, get_market_data_health
from app.middleware import install_middleware
from application.services.risk_advisor import RiskAdvisor, fresh
from application.services.market_data_health import MarketDataHealthRegistry
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository
from infrastructure.repositories.risk_reader import RiskReader, snapshot
from stock_analysis.config import BOND_COST

ROOT = "/api/v1/risk"
BUY = dict(ledger_type="manual_paper", code="123001", quantity=100, limit_price=100, stop_price=95)


@pytest.fixture
def env(tmp_path):
    path = tmp_path / "ledger.db"

    def connect():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db

    fusion = FusionPaperLedgerRepository(connection_factory=connect)
    fusion.ensure_schema()
    key = fusion.create_manual_paper_account("测试", 100_000)["account_id"]
    manual = ManualPaperLedgerRepository(connection_factory=connect)
    manual.ensure_schema()
    v2 = SQLitePaperAccountRepository(str(tmp_path / "v2.db"))
    reader = RiskReader(path, v2.database_path, path)
    service = RiskAdvisor(reader, BOND_COST.commission, BOND_COST.slippage)
    app = FastAPI()
    install_middleware(app)
    app.include_router(bp)
    app.dependency_overrides[get_risk_advisor] = lambda: service

    @app.get("/auth")
    def auth():
        return set_auth_cookie(Response())

    client = TestClient(app)
    client.get("/auth")
    return client, key, manual, v2, path


def preview(env, **kwargs):
    client, key, *_ = env
    return client.post(ROOT + "/assessments/orders", json={**BUY, "account_id": key, **kwargs})


def assess(env, ledger="manual_paper", key=None):
    return env[0].get(f"{ROOT}/accounts/{ledger}/{key or env[1]}/assessment")


def codes(report):
    return {r["rule_id"] for r in report["rule_results"]}


def test_cookie_scope_no_writes_and_empty_book(env):
    client, key, _, _, path = env
    before = path.read_bytes()
    assert client.get(ROOT + "/accounts").json()["unavailable"] == ["live_account"]
    assert assess(env, "v2_paper").status_code == 404
    assert assess(env, "unknown").status_code == 422
    result = assess(env)
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["positions"] == []
    assert result.json()["decision"] == "DATA_UNAVAILABLE"
    assert result.json()["entry_permission"] == "BLOCKED_DATA"
    assert "MARKET_DATA_HEALTH" in codes(result.json())
    report = preview(env).json()
    assert report["decision"] == "DATA_UNAVAILABLE" and not report["execution_authorized"]
    assert report["guard"] is None
    assert {"MARKET_STATUS", "QUOTE_TIME", "EVENT_COVERAGE"} <= codes(report)
    assert report["trial"]["risk_budget"] == 2000
    assert path.read_bytes() == before
    with snapshot(path) as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM fusion_manual_account")
    client.cookies.clear()
    assert client.get(ROOT + "/accounts").status_code == 401
    assert assess(env).status_code == preview(env).status_code == 401


@pytest.mark.parametrize("change", [
    {"code": "abc123"}, {"code": "１２３００１"}, {"quantity": 15}, {"quantity": True},
    {"quantity": -10}, {"limit_price": "NaN"}, {"stop_price": 100}, {"stop_price": 0},
    {"ledger_type": "live_account"}, {"ledger_type": "v2_paper"}, {"risk_reducing": True},
    {"side": "SELL"}, {"equity": 900000}, {"stop_price": 0.1234},
])
def test_order_contract(env, change):
    assert preview(env, **change).status_code == 422


def test_multiple_blockers_and_no_missing_db_creation(env, tmp_path):
    report = preview(env, quantity=1200).json()
    assert report["decision"] == "DATA_UNAVAILABLE"
    assert {"CASH", "STOP_BUDGET"} <= codes(report)
    assert report["trial"]["budget_max"] == 390
    cash = preview(env, quantity=1000, stop_price=99.99).json()
    assert cash["trial"]["budget_max"] == 990
    assert "CASH" in codes(cash) and "STOP_BUDGET" not in codes(cash)
    missing = tmp_path / "unknown.db"
    assert not RiskReader(missing, missing, missing).accounts()["accounts"]
    assert not missing.exists()


def test_partial_fill_reservations_and_broken_protection(env):
    _, key, repo, _, path = env
    now = datetime.now(timezone.utc)
    order = repo.create_order(key, "123001", "BUY", 100, 100,
                              (now - timedelta(minutes=2)).isoformat(),
                              (now + timedelta(minutes=20)).isoformat(), stop_price=95)
    before = preview(env).json()["trial"]
    assert Decimal(before["pending_risk"]) == Decimal("512")
    assert Decimal(before["protected_risk"]) == 0
    assert Decimal(preview(env, code="123002").json()["trial"]["pending_risk"]) == 0
    repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=(now - timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda order, position: dict(
            filled=True, quantity=50, price=99, fee=1, slippage=0.001,
            reserve_part=order["reserved_cash"] / 2, cash_cost=4951, position_quantity=50,
            average_cost=99, entry_fee=1))
    report = preview(env).json()
    assert report["orders"][0]["remaining"] == 50
    assert report["positions"][0]["protected_risk"] == 256
    assert Decimal(report["trial"]["pending_risk"]) == Decimal("256")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE fusion_manual_stop SET status='triggered'")
    broken = preview(env).json()
    assert broken["trial"] is None and "RESERVATIONS" in codes(broken)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE fusion_manual_account SET frozen_cash=0")
    assert "BALANCE" in codes(preview(env).json())


def test_v2_frozen_in_cash_and_missing_mark(env):
    _, _, _, repo, _ = env
    key = repo.create_account("V2", 10000)["account_id"]
    repo.submit_order(account_id=key, run_id="r", snapshot_id="s", symbol="123001", side="BUY",
                      quantity=10, limit_price=100, fee_rate=0.001, idempotency_key="buy",
                      signal_timestamp=datetime.now(timezone.utc), strategy_version="v")
    report = assess(env, "v2_paper", key).json()
    assert report["metrics"]["equity"] == 10000
    assert report["metrics"]["available_cash"] == pytest.approx(8999)
    assert report["metrics"]["exposure"] == pytest.approx(1001)
    with sqlite3.connect(repo.database_path) as db:
        db.execute("INSERT INTO paper_positions VALUES(?, '123002',10,0,93)", (key,))
    incomplete = assess(env, "v2_paper", key).json()
    assert "MARK" in codes(incomplete)
    assert incomplete["metrics"]["equity"] is None
    assert incomplete["positions"][0]["mark"] is None
    assert incomplete["positions"][0]["weight_pct"] is None
    assert incomplete["positions"][0]["unrealized_pnl_amount"] is None
    assert incomplete["positions"][0]["unrealized_pnl_pct"] is None
    assert incomplete["positions"][0]["stop_distance_pct"] is None


def test_live_snapshot_stale_cleared_and_unverified_event(env):
    with sqlite3.connect(env[-1]) as db:
        db.executescript("""
            CREATE TABLE em_account(ts,total,avail,market_value,withdraw,position_pnl,day_pnl);
            INSERT INTO em_account VALUES('2020-01-01 10:00:00',5000,3000,2000,0,20,10);
            CREATE TABLE em_position(code,name,num,avail,cost,buy_price,last,pnl_amt,pnl_pct,
                                     day_pnl,day_pnl_pct,updated_at);
            INSERT INTO em_position VALUES('123001','A',20,10,98,98,100,40,2,10,1,'2020-01-01 10:00:00');
            INSERT INTO em_position VALUES('123002','B',0,0,99,99,100,10,1,10,1,'2020-01-01 10:00:00');
            CREATE TABLE bond_profile_event_history(id,code,event_type,event_status,announced_date,
                            effective_date,last_trade_date,redemption_date,observed_at,source);
            INSERT INTO bond_profile_event_history VALUES(1,'123001','redeem','announced',NULL,NULL,
                            '2100-01-11','2100-01-10','2020-01-01','test');
        """)
    assert assess(env, "live_account", "unrelated").status_code == 404
    result = assess(env, "live_account", "eastmoney").json()
    assert len(result["positions"]) == 1 and result["positions"][0]["weight_pct"] == 40
    assert result["positions"][0]["weight"] == 40  # backward-compatible percentage alias
    assert result["positions"][0]["unrealized_pnl_amount"] == 40
    assert result["positions"][0]["unrealized_pnl_pct"] == pytest.approx((100 / 98 - 1) * 100)
    assert result["positions"][0]["stop_distance_pct"] is None
    assert result["metrics"]["exposure"] is None and result["orders"] is None
    assert {"ACCOUNT_TIME", "STOP_UNKNOWN", "BROKER_ORDERS", "REDEMPTION", "EVENT_CONFLICT"} <= codes(result)
    assert "BROKER_RECONCILIATION" not in codes(result)


def test_risk_dimensions_aggregate_bond_exposure_by_stock_and_industry():
    from application.services.risk_advisor import RiskAdvisor

    stamp = datetime.now(timezone(timedelta(hours=8))).isoformat()

    class Reader:
        def read(self, ledger, key, target=None):
            return {
                "account": {
                    "ts": stamp, "total": 1000, "avail": 900,
                    "market_value": 100, "day_pnl": 0,
                },
                "positions": [{
                    "code": "123001", "name": "转债A", "quantity": 10,
                    "cost": 9, "mark": 10, "as_of": stamp,
                }],
                "orders": [],
                "market": {
                    "123001": {
                        "tick": {
                            "ts": stamp, "price": 10, "trading_status": "trading",
                            "market_phase": "continuous", "best_bid": 9.99, "best_ask": 10.01,
                        },
                        "profile": {
                            "name": "转债A", "stock_code": "600001",
                            "industry": "测试行业", "updated_at": stamp,
                        },
                        "events": [],
                    },
                },
            }

    report = RiskAdvisor(Reader(), 0.0001, 0.0001).assess("live_account", "eastmoney")
    assert report["risk_dimensions"]["stock"]["status"] == "COMPLETE"
    assert report["risk_dimensions"]["stock"]["groups"][0]["stock_code"] == "600001"
    assert report["risk_dimensions"]["stock"]["groups"][0]["value"] == 100
    assert report["risk_dimensions"]["stock"]["groups"][0]["weight_pct"] == 10
    assert report["risk_dimensions"]["industry"]["groups"][0]["industry"] == "测试行业"
    assert report["risk_dimensions"]["industry"]["coverage_pct"] == 100


def test_risk_dimensions_missing_underlying_mapping_stays_partial():
    from application.services.risk_advisor import RiskAdvisor

    stamp = datetime.now(timezone(timedelta(hours=8))).isoformat()

    class Reader:
        def read(self, ledger, key, target=None):
            return {
                "account": {"ts": stamp, "total": 1000, "avail": 900,
                            "market_value": 100, "day_pnl": 0},
                "positions": [{"code": "123009", "quantity": 10, "cost": 9,
                               "mark": 10, "as_of": stamp}],
                "orders": [],
                "market": {"123009": {
                    "tick": {"ts": stamp, "price": 10, "trading_status": "trading",
                             "market_phase": "continuous", "best_bid": 9.99, "best_ask": 10.01},
                    "profile": None, "events": [],
                }},
            }

    report = RiskAdvisor(Reader(), 0.0001, 0.0001).assess("live_account", "eastmoney")
    assert report["risk_dimensions"]["stock"]["status"] == "PARTIAL"
    assert report["risk_dimensions"]["industry"]["status"] == "PARTIAL"
    assert report["risk_dimensions"]["stock"]["coverage_pct"] == 0
    assert report["risk_dimensions"]["industry"]["coverage_pct"] == 0
    assert "UNDERLYING_MAPPING" in {row["rule_id"] for row in report["rule_results"]}


def test_freshness_assumes_china_time_and_rejects_future():
    now = datetime(2026, 1, 1, 2, tzinfo=timezone.utc)
    assert fresh("2026-01-01 09:57:00", now)
    assert not fresh("2026-01-01 09:56:59", now)
    assert not fresh("2026-01-01 10:01:00", now)
    assert not fresh(None, now)

def test_t0_cards_use_sell_reservations_and_keep_unverified_evidence_unknown(env):
    client, key, manual, _, path = env
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    with sqlite3.connect(path) as db:
        db.execute(
            """INSERT INTO fusion_manual_position
               (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
                realized_pnl,opened_at,updated_at)
               VALUES ('pos-1',?,?,100,98,0,100,0,?,?)""",
            (key, "123001", stamp, stamp),
        )
        db.executescript("""
            CREATE TABLE bond_profile(
                code TEXT PRIMARY KEY,name TEXT,stock_code TEXT,expire_date TEXT,updated_at TEXT
            );
            CREATE TABLE market_tick(
                code TEXT,ts TEXT,price REAL,name TEXT,trading_status TEXT,market_phase TEXT,
                best_bid REAL,best_ask REAL,best_bid_size REAL,best_ask_size REAL,
                available_notional REAL
            );
            CREATE TABLE bond_profile_event_history(
                id INTEGER PRIMARY KEY,code TEXT,event_type TEXT,event_status TEXT,
                announced_date TEXT,effective_date TEXT,last_trade_date TEXT,
                redemption_date TEXT,observed_at TEXT,source TEXT
            );
        """)
        db.execute(
            "INSERT INTO bond_profile VALUES(?,?,?,?,?)",
            ("123001", "测试转债", "600001", "2030-01-01", stamp),
        )
        db.execute(
            "INSERT INTO market_tick VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("123001", stamp, 100, "测试转债", "trading", "continuous",
             99.9, 100.1, 500, 600, 50000),
        )
        db.execute(
            "INSERT INTO bond_profile_event_history VALUES(1,?,?,?,?,?,?,?,?,?)",
            ("123001", "redeem", "announced", None, None, None, "2030-01-01", stamp, "local-history"),
        )

    manual.create_order(
        account_id=key, code="123001", side="SELL", limit_price=100, quantity=30,
        signal_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(minutes=20)).isoformat(),
    )
    before = path.read_bytes()
    body = client.get(f"{ROOT}/accounts/manual_paper/{key}/read-only-cards").json()
    position = body["t0_sell_risk"]["positions"][0]
    assert position["available_quantity"] == 70
    assert position["frozen_quantity"] == 30
    assert position["mapping_status"] == "OBSERVED_UNVERIFIED"
    assert position["st_status"] == "UNKNOWN"
    assert position["delist_risk_status"] == "UNKNOWN"
    assert position["liquidity_status"] == "QUOTE_ONLY_UNVERIFIED"
    assert position["best_bid_size"] == 500
    assert position["best_ask_size"] == 600
    assert position["available_notional"] == 50000
    assert position["quote_time_semantics"] == "INGESTION_TIMESTAMP_NOT_EXCHANGE_TIME"
    assert position["redemption_source"] == "local-history"
    assert body["read_only"] is True and body["order_submission"] is False
    assert path.read_bytes() == before


def test_market_tick_optional_depth_columns_are_not_assumed(tmp_path):
    market = tmp_path / "market.db"
    with sqlite3.connect(market) as db:
        db.execute(
            """CREATE TABLE market_tick(
                code TEXT,ts TEXT,price REAL,name TEXT,trading_status TEXT,market_phase TEXT,
                best_bid REAL,best_ask REAL
            )"""
        )
        db.execute(
            "INSERT INTO market_tick VALUES(?,?,?,?,?,?,?,?)",
            ("123001", "2026-12-28 10:00:00", 100, "测试转债",
             "trading", "continuous", 99.9, 100.1),
        )
    reader = RiskReader(market, market, market)
    tick = reader._market({"123001"})["123001"]["tick"]
    assert tick["best_bid"] == 99.9 and tick["best_ask"] == 100.1
    assert "best_bid_size" not in tick
    assert "best_ask_size" not in tick
    assert "available_notional" not in tick


def test_read_only_risk_cards_api_fails_closed_without_order_side_effects(env):
    client, key, _, _, path = env
    before = path.read_bytes()

    response = client.get(f"{ROOT}/accounts/manual_paper/{key}/read-only-cards")

    assert response.status_code == 200
    body = response.json()
    assert body["read_only"] is True
    assert body["order_submission"] is False
    assert body["automatic_sell"] is False
    assert body["t0_sell_risk"]["data_status"] == "PARTIAL"
    assert "position_snapshot_empty" in body["t0_sell_risk"]["reason_codes"]
    assert body["entry_gate_15m"]["data_status"] == "UNKNOWN"
    assert body["entry_gate_15m"]["decision"] == "UNKNOWN"
    assert "15m_completed_bar" in body["entry_gate_15m"]["missing_fields"]
    assert path.read_bytes() == before


def test_market_data_health_api_is_read_only_and_diagnostics_are_paginated(env):
    client, *_ = env
    registry = MarketDataHealthRegistry()
    from time import monotonic
    for i in range(3):
        registry.record_attempt(
            "index_399006_15m", provider_id="eastmoney", success=False,
            started_at=monotonic(), error=RuntimeError(f"provider failure {i}"),
        )
    client.app.dependency_overrides[get_market_data_health] = lambda: registry

    snapshot = client.get(ROOT + "/market-data/health")
    assert snapshot.status_code == 200
    assert snapshot.json()["risk_impact"]["entry_blocked"] is True

    first = client.get(ROOT + "/market-data/health/index_399006_15m/diagnostics?limit=2&offset=0")
    second = client.get(ROOT + "/market-data/health/index_399006_15m/diagnostics?limit=2&offset=2")
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == 3
    assert len(first.json()["items"]) == 2
    assert len(second.json()["items"]) == 1


def test_risk_advisor_blocks_until_all_required_market_inputs_are_healthy(env):
    _, key, _, _, path = env
    registry = MarketDataHealthRegistry()
    reader = RiskReader(path, env[3].database_path, path)
    service = RiskAdvisor(reader, BOND_COST.commission, BOND_COST.slippage, market_health=registry)

    blocked = service.assess("manual_paper", key)
    assert blocked["entry_permission"] == "BLOCKED_DATA"
    assert "MARKET_DATA_HEALTH" in {row["rule_id"] for row in blocked["rule_results"]}

    from time import monotonic
    for component in ("index_399006_15m", "index_399006_daily", "market_tick"):
        registry.record_attempt(
            component, provider_id="eastmoney", success=True,
            started_at=monotonic(), quality_status="complete",
        )
    recovered = service.assess("manual_paper", key)
    assert recovered["entry_permission"] == "NOT_GRANTED"
    assert "MARKET_DATA_HEALTH" not in {row["rule_id"] for row in recovered["rule_results"]}


def test_manual_available_quantity_stays_unknown_when_reservation_column_is_absent(tmp_path):
    path = tmp_path / "legacy_manual.db"
    stamp = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE fusion_manual_account(
                account_id TEXT PRIMARY KEY,available_cash REAL,frozen_cash REAL,
                updated_at TEXT,status TEXT
            );
            CREATE TABLE fusion_manual_position(
                position_id TEXT,account_id TEXT,code TEXT,quantity INTEGER,
                average_cost REAL,last_price REAL,updated_at TEXT
            );
            CREATE TABLE fusion_manual_order(
                order_id TEXT,account_id TEXT,code TEXT,side TEXT,limit_price REAL,
                stop_price REAL,requested_quantity INTEGER,filled_quantity INTEGER,
                reserved_cash REAL,status TEXT,updated_at TEXT,created_at TEXT
            );
            CREATE TABLE fusion_manual_stop(
                stop_id TEXT,account_id TEXT,code TEXT,parent_order_id TEXT,status TEXT,
                requested_quantity INTEGER,filled_quantity INTEGER,stop_price REAL
            );
        """)
        db.execute("INSERT INTO fusion_manual_account VALUES('a',10000,0,?,'active')", (stamp,))
        db.execute(
            "INSERT INTO fusion_manual_position VALUES('p','a','123001',100,98,100,?)",
            (stamp,),
        )
        db.execute(
            """INSERT INTO fusion_manual_order VALUES(
               'o','a','123001','SELL',100,NULL,30,0,0,'pending',?,?)""",
            (stamp, stamp),
        )
        db.row_factory = sqlite3.Row
        result = RiskReader._manual(db, "a")
    assert result["positions"][0]["available"] is None
    assert result["positions"][0]["frozen_quantity"] is None


def test_manual_available_quantity_unknown_when_order_table_is_absent(tmp_path):
    path = tmp_path / "no_orders.db"
    stamp = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE fusion_manual_account(
                account_id TEXT PRIMARY KEY,available_cash REAL,frozen_cash REAL,
                updated_at TEXT,status TEXT
            );
            CREATE TABLE fusion_manual_position(
                position_id TEXT,account_id TEXT,code TEXT,quantity INTEGER,
                average_cost REAL,last_price REAL,updated_at TEXT
            );
        """)
        db.execute("INSERT INTO fusion_manual_account VALUES('a',10000,0,?,'active')", (stamp,))
        db.execute(
            "INSERT INTO fusion_manual_position VALUES('p','a','123001',100,98,100,?)",
            (stamp,),
        )
        db.row_factory = sqlite3.Row
        result = RiskReader._manual(db, "a")
    assert result["positions"][0]["available"] is None
