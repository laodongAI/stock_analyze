"""Authenticated, read-only risk reports and manual paper sizing."""
import asyncio
from decimal import Decimal
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from api.auth.auth import _auth_token
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.responses import err
from infrastructure.repositories.advisor_policies import Policy, history
from application.services.risk_advisor import RiskAccountNotFound
from app.dependencies import get_advisor_sources, get_candidate_query, get_intraday_query, get_risk_advisor, get_structure_query, get_tick_query, get_market_data_health

Ledger = Literal["manual_paper", "v2_paper", "live_account"]


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


bp = APIRouter(prefix="/api/v1/risk", dependencies=[Depends(no_cache)])


@bp.get("/policies")
def advisor_policies(service=Depends(get_risk_advisor)):
    return {"versions":history(service.reader.store)}


@bp.post("/policies")
def schedule_policy(body: Policy, request: Request, service=Depends(get_risk_advisor)):
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return err("必须从本站提交配置",403)
    try:
        return {"versions":history(service.reader.store,body)}
    except (sqlite3.IntegrityError, ValueError):
        return err("版本重复或生效日未晚于今日及末版",409)


@bp.get("/evidence/{section}/{code}")
def advisor_source(section: Literal["depth", "disclosures", "sector"], code: str = Path(pattern=r"^[0-9]{6}$"),
                   period: Literal["1","5"]="5", sources=Depends(get_advisor_sources)):
    try:
        return sources[section](code, period) if section=="sector" else sources[section](code)
    except Exception:
        return err("外部证据暂不可用，请复核原始数据源", 503)


@bp.get("/structure/{asset}/{code}")
def structure(asset: Literal["bond", "stock"], code: str = Path(pattern=r"^[0-9]{6}$"),
              query=Depends(get_structure_query)):
    try:
        return query(asset, code)
    except (sqlite3.Error, ValueError, TypeError):
        return err("无法获取有效的收盘行情，请核对代码、资产类别和本地行情库", 409)


@bp.get("/structure/{asset}/{code}/intraday")
def intraday(asset: Literal["bond", "stock"], period: Literal["1", "5", "15", "30", "60"],
             code: str = Path(pattern=r"^[0-9]{6}$"),
             since: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"),
             query=Depends(get_intraday_query)):
    try:
        return query(asset, code, period, since=since)
    except (sqlite3.Error, ValueError, TypeError):
        return err("没有可用的已结束分钟线，请核对代码、周期与本地行情库", 409)


@bp.websocket("/watch/{code}")
async def watch_quote(socket: WebSocket, code: str = Path(pattern=r"^[0-9]{6}$"),
                      query=Depends(get_tick_query)):
    # HTTP middleware does not run during a WebSocket handshake.
    scheme = "https" if socket.url.scheme == "wss" else "http"
    if (socket.cookies.get("sa_auth") != _auth_token or
            socket.headers.get("origin") != f"{scheme}://{socket.headers.get('host')}"):
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        while True:
            tick = await run_in_threadpool(query, code)
            await socket.send_json({"code": code, "tick": tick})
            await asyncio.sleep(2)
    except (WebSocketDisconnect, OSError):
        return
    except (sqlite3.Error, ValueError):
        await socket.close(code=1011)


class ManualBuy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ledger_type: Literal["manual_paper"]
    account_id: str = Field(min_length=1, max_length=128)
    code: str = Field(pattern=r"^[0-9]{6}$")
    quantity: int = Field(strict=True, ge=10, le=1_000_000_000, multiple_of=10)
    limit_price: Decimal = Field(ge=Decimal("0.01"), max_digits=12, decimal_places=3)
    stop_price: Decimal = Field(ge=Decimal("0.01"), max_digits=12, decimal_places=3)

    @model_validator(mode="after")
    def validate_stop(self):
        if self.stop_price >= self.limit_price:
            raise ValueError("止损价必须低于限价")
        return self


@bp.get("/candidates")
def candidate_list(period: Literal["5","15"], query=Depends(get_candidate_query)):
    try:
        return query(period)
    except (sqlite3.Error, ValueError, TypeError):
        return err("候选池数据不完整，请核对行情库和在市清单", 409)


@bp.get("/market-data/health")
def market_data_health_snapshot(service=Depends(get_market_data_health)):
    """Read-only current health evidence for risk-critical market-data paths."""
    return service.snapshot()


@bp.get("/market-data/health/{component_id}/diagnostics")
def market_data_health_diagnostics(
    component_id: Literal["index_399006_15m", "index_399006_daily", "market_tick"],
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    service=Depends(get_market_data_health),
):
    """Read-only, bounded and sanitized diagnostics for one market-data path."""
    try:
        return service.diagnostics(component_id, limit=limit, offset=offset)
    except ValueError:
        return err("未知的数据健康组件", 404)


@bp.get("/accounts")
def accounts(service=Depends(get_risk_advisor)):
    return service.reader.accounts()


def report(service, ledger, key, intent=None):
    try:
        return service.assess(ledger, key, intent)
    except RiskAccountNotFound:
        return err("指定账本中不存在该账户", 404)
    except sqlite3.Error:
        return err("DATA_UNAVAILABLE，账本暂不可读或缺少必要数据表", 503)
    except ValueError as exc:
        return err(f"DATA_UNAVAILABLE，{exc}", 409)


@bp.get("/accounts/{ledger_type}/{account_id}/assessment")
def assessment(ledger_type: Ledger, account_id: str, service=Depends(get_risk_advisor)):
    return report(service, ledger_type, account_id)


@bp.post("/assessments/orders")
def preview(body: ManualBuy, service=Depends(get_risk_advisor)):
    return report(service, body.ledger_type, body.account_id,
                  body.model_dump(exclude={"ledger_type", "account_id"}))
