from datetime import datetime
from functools import partial
import sqlite3

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from api.auth.auth import set_auth_cookie
from api.v1.routers.risk import bp
from app.dependencies import get_intraday_query, get_tick_query
from app.middleware import install_middleware
from application.services.risk_advisor import SHANGHAI
from domains.market.indicator_math import macd_values, rsi_values, kdj_values
from infrastructure.repositories.intraday_reader import intraday_inputs
from infrastructure.repositories.risk_reader import RiskReader
from infrastructure.repositories.structure_reader import _ends


def at(h, m):
    return datetime(2026, 12, 18, h, m, tzinfo=SHANGHAI)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "quotes.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE daily_bar(asset,code,date);
            CREATE TABLE universe(code,name,stock_code,stock_name,convert_price,updated_at);
            INSERT INTO universe VALUES('118064','A','688300','B',50,'2026-12-11');
            CREATE TABLE minute_bar(asset,code,period,dt,open,close,low,high,volume,
                                    volume_source,volume_unit,volume_mode,volume_period);
        """)
        for day in (11,14,15,16,17,18):
            date = f"2026-12-{day}"
            db.execute("INSERT INTO daily_bar VALUES('index','000001',?)", (date,))
            for asset, code in (("bond","118064"),("stock","688300")):
                for i,slot in enumerate(_ends(5)):
                    price = 100+i+(10 if asset=="stock" else 0)
                    db.execute("""INSERT INTO minute_bar VALUES(?,?,'5',?,?,?,?,?,?,
                            'provider','手','per_bar',5)""",
                        (asset,code,date+" "+slot,price,price+1,price-1,price+2,
                         (20 if day==18 else 10)*(i+1)))
    return path,partial(intraday_inputs,RiskReader(path,None,path),"bond","118064")


@pytest.mark.parametrize("period", [5,15,30,60])
def test_closed_bars_and_volume_across_lunch(repo,period):
    path,query=repo
    before=path.read_bytes()
    data=query(period,now=at(14,2))
    latest=data["bars"][-1]
    assert latest["time"]=="2026-12-18 14:00:00"
    assert latest["ohlc"]==[136-period//5,136,135-period//5,137]
    assert latest["ratio"]==2 and latest["baseline"]==latest["volume"]/2
    assert latest["stock"]==146
    assert not data["pending"] and not data["forming"]
    assert query(period,now=at(12,59))["as_of"].endswith("11:30:00")
    assert path.read_bytes()==before


def test_forming_bar_cannot_change_signals_and_incremental_corrections(repo):
    path,query=repo
    first=query(15,now=at(13,15))
    next_bar=query(15,now=at(13,26))
    assert first["bars"]==next_bar["bars"]
    assert next_bar["forming"]["time"].endswith("13:25:00")
    assert next_bar["forming"]["ends"].endswith("13:30:00")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE minute_bar SET high=999 WHERE dt='2026-12-18 13:15:00'")
    delta=query(15,now=at(13,30),since=first["as_of"])
    assert delta["incremental"] and len(delta["bars"])==4
    assert delta["bars"][-2]["ohlc"][3]==999
    assert delta["as_of"].endswith("13:30:00")


def test_context_excludes_future_prices_and_uses_bond_profile(repo):
    path, query = repo
    with sqlite3.connect(path) as db:
        db.executescript("""
            ALTER TABLE daily_bar ADD COLUMN close REAL;
            UPDATE daily_bar SET close=100;
            CREATE TABLE bond_profile(code,stock_code,industry);
            INSERT INTO bond_profile VALUES('118064','688300','行业');
            CREATE TABLE market_tick(code,ts,premium,convert_price);
            INSERT INTO market_tick VALUES('118064','2026-12-17 15:00:01',12,50);
            INSERT INTO market_tick VALUES('118064','2026-12-18 15:00:01',45,50);
        """)
        for asset, code in (("index","000001"),("index","399001"),("index","399006"),
                            ("index","000688"),("sector","行业")):
            db.execute("""INSERT INTO minute_bar SELECT ?,?,period,dt,open,close,low,high,volume,
                volume_source,volume_unit,volume_mode,volume_period FROM minute_bar WHERE asset='stock'""",
                (asset,code))
        db.execute("DELETE FROM minute_bar WHERE asset='bond' AND dt>'2026-12-18 13:15:00'")
    context = query(15, now=at(14,0))["context"]
    assert [i["code"] for i in context["indices"]] == ["000001","399001","399006"]
    assert context["sector"]["name"] == "行业"
    assert context["history"] == [dict(day="2026-12-17", premium=12, conversion=50)]
    assert {x["time"] for x in [*context["indices"],context["sector"],context["stock"],context["stock_bars"][-1]]} == {
        "2026-12-18 13:15:00"}


def test_gap_discards_earlier_bars_and_never_bridges_sessions(repo):
    path,query=repo
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM minute_bar WHERE dt='2026-12-18 13:10:00'")
    stale=query(60,now=at(14,30))
    assert stale["pending"].endswith("14:00:00")
    assert stale["as_of"].endswith("11:30:00")
    assert not query(60,now=at(13,30))["forming"]
    reset=query(60,now=at(15,0),since=stale["as_of"])
    assert len(reset["bars"])==1 and not reset["incremental"] and reset["gap"]
    for name in ("dif","dea","hist","k","d","j","rsi","ratio"):
        assert reset["bars"][0][name] is None


@pytest.mark.parametrize("change",["volume_unit='张'","volume_source='other'","volume_mode=NULL",
                                    "volume_period=1","volume=-1"])
def test_incompatible_volume_keeps_price_without_confirmation(repo,change):
    path,query=repo
    with sqlite3.connect(path) as db:
        db.execute(f"UPDATE minute_bar SET {change} WHERE dt='2026-12-18 14:55:00'")
    last=query(30,now=at(15,0))["bars"][-1]
    assert last["volume"] is None and last["ratio"] is None
    assert last["ohlc"][1]==148


def test_shared_indicators_and_stock_alignment(repo):
    path,query=repo
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM minute_bar WHERE asset='stock' AND dt='2026-12-18 14:55:00'")
    bars=query(15,now=at(15,0))["bars"]
    c=[b["ohlc"][1] for b in bars]
    assert bars[-1]["stock"] is None and bars[-2]["stock"] is not None
    assert bars[-1]["hist"]==macd_values(c)[2][-1]
    assert bars[-1]["rsi"]==rsi_values(c)[-1]
    assert bars[-1]["j"]==kdj_values([b["ohlc"][3] for b in bars],[b["ohlc"][2] for b in bars],c)[2][-1]


def test_minute_and_socket_auth_and_boundaries(repo):
    path,query=repo
    app=FastAPI()
    install_middleware(app)
    app.include_router(bp)
    app.get("/auth")(lambda: set_auth_cookie(Response()))
    app.dependency_overrides[get_intraday_query]=lambda: partial(intraday_inputs,RiskReader(path,None,path),now=at(15,0))
    app.dependency_overrides[get_tick_query]=lambda: lambda code: {"price":101}
    client=TestClient(app)
    endpoint="/api/v1/risk/structure/bond/118064/intraday?period="
    socket="/api/v1/risk/watch/118064"
    origin={"origin":"http://testserver"}
    assert client.get(endpoint+"5").status_code==401
    with pytest.raises(WebSocketDisconnect),client.websocket_connect(socket,headers=origin):
        pass
    client.get("/auth")
    assert client.get(endpoint+"10").status_code==422
    assert client.get(endpoint+"15&since=bad").status_code==422
    assert client.get(endpoint+"60").headers["cache-control"]=="no-store"
    with pytest.raises(WebSocketDisconnect),client.websocket_connect(socket,headers={"origin":"https://other"}):
        pass
    with client.websocket_connect(socket,headers=origin) as ws:
        assert ws.receive_json()=={"code":"118064","tick":{"price":101}}


def test_review_is_point_in_time_and_validated(tmp_path):
    import json
    from infrastructure.repositories.advisor_evidence import reviewed_terms

    path = tmp_path / "review.json"
    base = dict(reviewed_at="2026-12-18T10:30:00", operator="reviewer", source="source",
                call_days=14, reset_days=5, terms_verified=True, call_announced=False)
    for change in ({"operator":""},{"call_days":31},{"call_days":True},{"terms_verified":"yes"},
                   {"call_required_days":0},{"call_required_days":31},
                   {"reviewed_at":"2026-12-18T11:00:00"},{}):
        path.write_text(json.dumps({"2026-12-18":{"118064":dict(base,**change)}}))
        result=reviewed_terms(path,"118064",at(10,31))
        assert result == ({} if change else base)


def test_same_slot_candidate_uses_previous_twenty_bars(repo):
    from infrastructure.repositories.risk_candidates import _breakout

    path,_=repo
    days=[f"2026-12-{d}" for d in (11,14,15,16,17,18)]
    with sqlite3.connect(path) as db:
        end=days[-1]+" 15:00:00"
        db.execute("UPDATE minute_bar SET high=160,close=159 WHERE dt=?", (end,))
        signal=_breakout(db,"118064",days,5,end)
        assert signal["ratio"]==2 and signal["above_high"]
        db.execute("UPDATE minute_bar SET volume_source='different' WHERE dt=?", (days[0]+" 15:00:00",))
        assert _breakout(db,"118064",days,5,end) is None

def test_t_inputs_independent_periods_and_no_forming_or_daily_lookahead(repo):
    path, query = repo
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE daily_bar ADD COLUMN close REAL')
        db.execute("INSERT INTO daily_bar VALUES('bond','118064','2026-12-17',143)")
        db.execute("INSERT INTO daily_bar VALUES('bond','118064','2026-12-18',999)")
    result = query(30, now=at(13, 26))
    t = result['t_strategy']
    assert t['five'][-1]['time'].endswith('13:25:00')
    assert t['fifteen'][-1]['time'].endswith('13:15:00')
    assert t['daily'] == [dict(time='2026-12-17', close=143)]
    assert t['five'][-1]['ratio'] == 2
    assert all(b['time'] <= result['checked'] for b in t['five'] + t['fifteen'])
