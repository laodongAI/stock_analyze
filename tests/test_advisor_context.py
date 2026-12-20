from datetime import date, datetime, timedelta
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.v1.routers.risk import bp
from app.dependencies import get_risk_advisor
from application.services.risk_advisor import SHANGHAI
from application.services.sub_chart_query import SubChartQueryService
from infrastructure.market_data.providers import advisor_sources as sources
from infrastructure.repositories.advisor_context import BENCHMARKS, sector_proof


def test_three_benchmarks_only():
    service = SubChartQueryService(stock_page=None, index_page=lambda code, *_: (code, False),
                                   chart_payload=lambda code, **_: {"symbol":code},
                                   max_bars_by_period={}, supported_periods=("5",))
    assert [service.query(k,"","5")["symbol"] for k in ("sh","sz","cyb")] == list(BENCHMARKS) == [
        "000001","399001","399006"]
    with pytest.raises(ValueError):
        service.query("star","","5")


def test_depth_units_missing_level_and_crossed_book():
    cells = ["债", "105", "100", "110"] + ["0"]*6
    cells += [str(x) for i in range(5) for x in (90+i,109.99-i)]
    cells += [str(x) for i in range(5) for x in (290+i,110.01+i)]
    cells += ["2026-12-18", "15:00:02"]
    book = sources.parse_book(",".join(cells))
    assert book["bids"][0]==[109.99,90] and book["asks"][-1]==[114.01,294]
    assert book["spread"]==pytest.approx(2/110*100)
    cells[21]="109.5"
    assert sources.parse_book(",".join(cells))["spread"] is None
    cells[10]="0"
    assert sources.parse_book(",".join(cells))["bids"][0] is None
    with pytest.raises(ValueError):
        sources.parse_book("incomplete")


def test_official_notice_requires_both_codes_and_distinct_events():
    header="证券代码：688300 转债代码：118064 "
    def parse(body):
        return sources.extract_notice(header+body,"118064","688300")
    window="回售申报期：2026年12月24日至2026年12月30日 回售期间停止转股"
    assert parse(window)=={"sellback":["2026-12-24","2026-12-30"],"conversion_paused":True}
    assert sources.extract_notice(header+window,"118065","688300")=={}
    assert sources.extract_notice(header+window,"118064","688301")=={}
    assert parse("不提前赎回") == {"no_call_notice":True}
    assert parse("调整后转股价格：12.30元 转股价格调整生效日：2027年1月5日")["new_conversion"]==12.3
    assert parse("赎回登记日：2026年12月30日 最后交易日：2026年12月25日")["call"]
    assert "call" not in parse("赎回登记日：2026年12月30日")


def test_notice_pagination_inconsistent_totals_are_not_proof(monkeypatch):
    pages=[]
    def post(url,data,**kwargs):
        page=data["pageNum"]
        pages.append(page)
        item=dict(secCode="688300",adjunctUrl=f"finalpage/2026-12-17/{page}.PDF",announcementTitle="回售")
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{
            "totalAnnouncement":0,"hasMore":page==1,"announcements":[item]})
    monkeypatch.setattr(sources.requests,"post",post)
    monkeypatch.setattr(sources,"_document",lambda *_: {"fields":{}})
    result=sources._notices.__wrapped__("118064","688300","联瑞转债",date(2026,12,20),1)
    assert pages==[1,2] and result["fetched"]==2
    assert result["total"] is None and not result["search_complete"]


def test_sector_proof_is_fresh_and_scoped(tmp_path):
    now=datetime(2026,12,18,10,15,tzinfo=SHANGHAI)
    reader=SimpleNamespace(store=tmp_path/"store.db")
    proof=dict(time="2026-12-18 10:14:45",sector="行业",source="fixture",
               stock_status="continuous",rising=2,total=3,leader_broken=False)
    (tmp_path/"risk_context_snapshot.json").write_text(json.dumps({"688300":proof}),encoding="utf8")
    assert sector_proof(reader,"行业","688300",now)==proof
    assert not sector_proof(reader,"其他","688300",now)
    assert not sector_proof(reader,"行业","688300",now+timedelta(seconds=1))


def test_policy_api_append_only_same_origin_and_future(tmp_path):
    app=FastAPI()
    app.include_router(bp)
    app.dependency_overrides[get_risk_advisor]=lambda:SimpleNamespace(reader=SimpleNamespace(store=tmp_path/"store.db"))
    client=TestClient(app)
    route="/api/v1/risk/policies"
    tier=dict(callDays=10,exitDays=5,resetDays=15,premium=50,swing=10,drop=15,
              callRemaining=3,weakDays=2,floorMonths=6,hotRatio=2)
    today=datetime.now(SHANGHAI).date()
    first=max(today,date(2026,12,20))+timedelta(days=1)
    limits=dict(block=35,reduce=55,tighten=75,cooldown=180,maxWeight=20,sectorWeight=35,maxSpread=30,discount=.1)
    body=dict(version="test-v1",operator="tester",effective_from=first.isoformat(),
              groups=dict(equity=tier,balanced=tier,debt=tier),limits=limits)
    assert client.get(route).json()=={"versions":[]}
    assert client.post(route,json=body,headers={"Origin":"https://elsewhere"}).status_code==403
    client.headers.update({"Origin":"http://testserver"})
    assert client.post(route,json=dict(body,operator=" ")).status_code==422
    assert client.post(route,json=dict(body,limits=dict(limits,reduce=30))).status_code==422
    assert client.post(route,json=dict(body,effective_from=today.isoformat())).status_code==409
    assert client.post(route,json=body).status_code==200
    assert client.post(route,json=dict(body,effective_from=(first+timedelta(days=1)).isoformat())).status_code==409
    rows=client.get(route).json()["versions"]
    assert len(rows)==1 and rows[0].pop("created_at") and rows[0]==body
