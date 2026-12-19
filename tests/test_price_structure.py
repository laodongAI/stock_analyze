from datetime import datetime
from functools import partial
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.v1.routers.risk import bp
from app.dependencies import get_structure_query
from app.middleware import install_middleware
from application.services.risk_advisor import SHANGHAI
from infrastructure.repositories.risk_reader import RiskReader
from infrastructure.repositories.structure_reader import _ends, structure_inputs


@pytest.fixture
def inputs(tmp_path):
    path = tmp_path / "local.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE daily_bar(asset,code,date,open,close,low,high,volume);
            CREATE TABLE minute_bar(asset,code,period,dt,open,close,low,high,volume,
                                    volume_source,volume_unit,volume_mode,volume_period);
            CREATE TABLE bond_profile(code,name,stock_code,stock_name);
            INSERT INTO bond_profile VALUES('123001','测试转债','600001','测试正股');
        """)
        for i in range(1,9):
            day = f"2026-12-{i:02d}"
            for asset, code in (("bond","123001"), ("stock","600001"), ("index","000001")):
                db.execute("INSERT INTO daily_bar VALUES(?,?,?,101,102,90,110,?)",
                           (asset,code,day,1000 if i < 6 else 100))
            for j, slot in enumerate(_ends(15)):
                db.execute("""INSERT INTO minute_bar VALUES('bond','123001','15',?,100,?,90,120,?,
                           'source','手','per_bar',15)""", (day+" "+slot,100+j, 20 if i==7 else 10))
    reader = RiskReader(path, None, path)
    return path, partial(structure_inputs, reader, now=datetime(2026,12,8,14,59,tzinfo=SHANGHAI))


def test_closed_session_excludes_current_day_and_aligns_stock_and_index(inputs):
    path, query = inputs
    before = path.read_bytes()
    data = query("bond", "123001")
    assert data["as_of"] == data["latest_session"] == "2026-12-07"
    assert data["stock"][-1]["time"] == data["index"][-1]["time"] == data["as_of"]
    assert data["daily"][-1]["ohlc"] == (101,102,90,110)
    assert data["volume_ratio"] == 2
    assert data["periods"]["60"][0]["ohlc"] == [100,103,90,120]
    assert data["periods"]["60"][2]["time"] == "2026-12-01 14:00:00"
    assert query("stock","600001")["stock"] == []
    assert query("bond","123001",now=datetime(2026,12,8,15,1,tzinfo=SHANGHAI))["as_of"] == "2026-12-08"
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["volume_source='second'", "volume_unit='张'", "volume_mode=NULL",
                                   "volume_period='5'", "volume=-1", "low=230", "dt='2026-12-05 09:46:00'"])
def test_incomparable_or_incomplete_sessions_suppress_volume(inputs, change):
    path, query = inputs
    with sqlite3.connect(path) as db:
        db.execute(f"UPDATE minute_bar SET {change} WHERE dt='2026-12-05 09:45:00'")
    data = query("bond", "123001")
    assert data["volume_ratio"] is None
    assert data["volume_source"] is None


def test_structure_endpoint_requires_auth_and_validates_parameters(inputs):
    from api.auth.auth import set_auth_cookie
    from fastapi.responses import Response

    path, query = inputs
    app = FastAPI()
    install_middleware(app)
    app.include_router(bp)
    app.dependency_overrides[get_structure_query] = lambda: query
    app.get("/auth")(lambda: set_auth_cookie(Response()))
    client = TestClient(app)
    uri = "/api/v1/risk/structure/bond/123001"
    assert client.get(uri).status_code == 401
    client.get("/auth")
    assert client.get(uri).json()["volume_ratio"] == 2
    assert client.get(uri + "a").status_code == 422
    assert client.get(uri.replace("bond","fund")).status_code == 422
    with sqlite3.connect(path) as db:
        db.execute("UPDATE daily_bar SET high=30 WHERE asset='bond'")
    assert client.get(uri).status_code == 409


def test_volume_windows_do_not_mix_periods_or_look_ahead(inputs):
    path, query = inputs
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM minute_bar WHERE dt='2026-12-07 10:00:00'")
        for i in range(1, 8):
            for slot in _ends(5):
                db.execute("""INSERT INTO minute_bar VALUES('bond','123001','5',?,101,102,100,105,?,
                           'five','手','per_bar',5)""", (f"2026-12-{i:02d} "+slot, 30 if i == 7 else 10))
    data = query("bond", "123001")
    windows = data["volume_windows"]
    assert list(sorted(windows)) == ["2026-12-06", "2026-12-07"]
    assert windows["2026-12-06"]["period"] == 15 and windows["2026-12-06"]["ratio"] == 1
    assert windows["2026-12-07"]["period"] == 5
    assert windows["2026-12-07"]["volume"] == 1440
    assert data["volume_ratio"] == 3
    assert data["costs"]["lot_size"] == 10
    assert query("stock", "600001")["costs"]["lot_size"] == 100
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM minute_bar WHERE period='5' AND dt='2026-12-04 10:00:00'")
    assert query("bond", "123001")["volume_ratio"] is None


def test_no_positive_volume_is_not_fill_evidence(inputs):
    path, query = inputs
    with sqlite3.connect(path) as db:
        db.execute("UPDATE daily_bar SET volume=0 WHERE date='2026-12-07'")
    assert not query("bond", "123001")["daily"][-1]["has_volume"]
