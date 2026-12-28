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
from backend.strategy_v2.application.cb15m_entry_gate import evaluate_cb15m_entry_gate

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


class T0SellPositionDTO(BaseModel):
    code: str
    quantity: int
    available_quantity: int | None = None
    frozen_quantity: int | None = None
    cost_price: float | None = None
    mark_price: float | None = None
    weight_pct: float | None = None
    unrealized_pnl_amount: float | None = None
    unrealized_pnl_pct: float | None = None
    stop_price: float | None = None
    stop_distance_pct: float | None = None
    best_bid: float | None = None
    best_ask: float | None = None
    quote_ts: str | None = None
    quote_time_semantics: str = "INGESTION_TIMESTAMP_NOT_EXCHANGE_TIME"
    trading_status: str | None = None
    market_phase: str | None = None
    redemption_status: str | None = None
    last_trade_date: str | None = None
    redemption_date: str | None = None
    redemption_source: str | None = None
    redemption_observed_at: str | None = None
    underlying_code: str | None = None
    industry: str | None = None
    mapping_status: str = "UNKNOWN"
    st_status: str = "UNKNOWN"
    delist_risk_status: str = "UNKNOWN"
    liquidity_status: str = "UNKNOWN"
    best_bid_size: float | None = None
    best_ask_size: float | None = None
    available_notional: float | None = None
    reason_codes: list[str] = Field(default_factory=list)


class T0SellRiskDTO(BaseModel):
    assessment_id: str
    account_id: str
    ledger_type: Ledger
    as_of: str
    data_status: Literal["COMPLETE", "PARTIAL", "UNKNOWN"]
    reason_codes: list[str] = Field(default_factory=list)
    account_risk: dict[str, float | str | None] = Field(default_factory=dict)
    positions: list[T0SellPositionDTO] = Field(default_factory=list)


class EntryGate15mDTO(BaseModel):
    assessment_id: str
    as_of: str
    rule_version: str | None = None
    data_status: Literal["COMPLETE", "PARTIAL", "UNKNOWN"] = "UNKNOWN"
    decision: Literal["ALLOW", "BLOCK", "UNKNOWN"] = "UNKNOWN"
    reason_codes: list[str] = Field(default_factory=lambda: ["15M_FEATURE_GATE_NOT_CONNECTED"])
    bar_timestamp: str | None = None
    time_semantics: str | None = None
    provider: str | None = None
    source_batch_id: str | None = None
    freshness_status: str | None = None
    ohlcv: dict[str, float | None] = Field(default_factory=dict)
    indicators: dict[str, float | str | None] = Field(default_factory=dict)
    market_context: dict[str, str | float | None] = Field(default_factory=dict)
    bond_risk: dict[str, str | float | None] = Field(default_factory=dict)
    account_risk: dict[str, float | str | None] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=lambda: [
        "15m_completed_bar", "time_semantics", "provider_contract",
        "MACD", "KDJ", "volume_confirmation", "underlying_linkage",
        "premium_rate", "call_status", "liquidity", "risk_budget",
    ])


class RiskReadOnlyCardsDTO(BaseModel):
    t0_sell_risk: T0SellRiskDTO
    entry_gate_15m: EntryGate15mDTO
    read_only: Literal[True] = True
    order_submission: Literal[False] = False
    automatic_sell: Literal[False] = False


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


@bp.get("/entry-gate/15m/{code}", response_model=EntryGate15mDTO)
def entry_gate_15m(
    code: str = Path(pattern=r"^[0-9]{6}$"),
    query=Depends(get_intraday_query),
):
    """Read-only 15m indicator diagnostics; never grants entry authorization."""
    try:
        payload = query("bond", code, "15")
        if not isinstance(payload, dict):
            payload = {}
        result = evaluate_cb15m_entry_gate(market_payload=payload, code=code)
    except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
        result = evaluate_cb15m_entry_gate(market_payload={}, code=code)
        result["reason_codes"] = sorted(set(result["reason_codes"] + ["INTRADAY_SOURCE_UNAVAILABLE"]))
        result["missing_fields"] = sorted(set(result["missing_fields"] + ["15m_market_payload"]))
        result["market_context"]["source_error"] = type(exc).__name__
    return result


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


@bp.get("/accounts/{ledger_type}/{account_id}/read-only-cards",
        response_model=RiskReadOnlyCardsDTO)
def read_only_risk_cards(ledger_type: Ledger, account_id: str,
                         service=Depends(get_risk_advisor)):
    """Read-only T+0 exit diagnostics and 15m entry-gate contract; never places orders."""
    assessed = report(service, ledger_type, account_id)
    if not isinstance(assessed, dict) or "positions" not in assessed:
        return assessed

    missing_sell: set[str] = set()
    position_rows = []
    for position in assessed.get("positions") or []:
        code = position["code"]
        market = (assessed.get("market") or {}).get(code) or {}
        tick = market.get("tick") or {}
        events = market.get("events") or []
        redemption = next((event for event in events
                           if event.get("event_type") == "redeem"), None)
        profile = market.get("profile") or {}
        rule_ids = {
            row.get("rule_id") for row in assessed.get("rule_results") or []
            if row.get("code") == code
        }
        available = position.get("available")
        quantity = int(position["quantity"])
        row_missing = []
        if available is None:
            row_missing.append("available_quantity")
        if position.get("mark") is None:
            row_missing.append("mark_price")
        if not tick.get("best_bid") or not tick.get("best_ask"):
            row_missing.append("two_sided_quote")
        if not position.get("stops"):
            row_missing.append("verified_stop_protection")
        if not profile.get("stock_code"):
            row_missing.append("underlying_mapping")
        else:
            row_missing.append("underlying_mapping_verification")
        if "ST_DELIST_RISK" not in rule_ids:
            row_missing.append("st_status")
        if "DELIST_RISK" not in rule_ids:
            row_missing.append("delist_risk_status")
        if not (tick.get("best_bid_size") and tick.get("best_ask_size")
                and tick.get("available_notional")):
            row_missing.append("liquidity_depth")
        missing_sell.update(row_missing)
        position_rows.append(T0SellPositionDTO(
            code=code, quantity=quantity, available_quantity=available,
            frozen_quantity=(quantity - int(available)) if available is not None else None,
            cost_price=position.get("cost"), mark_price=position.get("mark"),
            weight_pct=position.get("weight_pct"),
            unrealized_pnl_amount=position.get("unrealized_pnl_amount"),
            unrealized_pnl_pct=position.get("unrealized_pnl_pct"),
            stop_price=max(position.get("stops") or []) if position.get("stops") else None,
            stop_distance_pct=position.get("stop_distance_pct"),
            best_bid=tick.get("best_bid"), best_ask=tick.get("best_ask"),
            quote_ts=tick.get("ts"), trading_status=tick.get("trading_status"),
            market_phase=tick.get("market_phase"),
            redemption_status=redemption.get("event_status") if redemption else None,
            last_trade_date=redemption.get("last_trade_date") if redemption else None,
            redemption_date=redemption.get("redemption_date") if redemption else None,
            redemption_source=redemption.get("source") if redemption else None,
            redemption_observed_at=redemption.get("observed_at") if redemption else None,
            underlying_code=profile.get("stock_code"), industry=profile.get("industry"),
            mapping_status=("OBSERVED_UNVERIFIED" if profile.get("stock_code") else "UNKNOWN"),
            st_status=("RISK_FLAG" if "ST_DELIST_RISK" in rule_ids else "UNKNOWN"),
            delist_risk_status=("RISK_FLAG" if "DELIST_RISK" in rule_ids else "UNKNOWN"),
            liquidity_status=("QUOTE_ONLY_UNVERIFIED"
                              if tick.get("best_bid") and tick.get("best_ask") else "UNKNOWN"),
            best_bid_size=tick.get("best_bid_size"), best_ask_size=tick.get("best_ask_size"),
            available_notional=tick.get("available_notional"),
            reason_codes=row_missing,
        ))

    if not position_rows:
        missing_sell.add("position_snapshot_empty")
    sell = T0SellRiskDTO(
        assessment_id=assessed["assessment_id"], account_id=account_id,
        ledger_type=ledger_type, as_of=assessed["as_of"],
        data_status="PARTIAL" if missing_sell else "COMPLETE",
        reason_codes=sorted(missing_sell),
        account_risk={
            key: value for key, value in (assessed.get("metrics") or {}).items()
            if isinstance(value, (int, float)) or value is None
        },
        positions=position_rows,
    )
    entry = EntryGate15mDTO(
        assessment_id=assessed["assessment_id"], as_of=assessed["as_of"],
        account_risk={
            key: value for key, value in (assessed.get("metrics") or {}).items()
            if isinstance(value, (int, float)) or value is None
        },
        reason_codes=["15M_FEATURE_GATE_NOT_CONNECTED"],
    )
    return RiskReadOnlyCardsDTO(t0_sell_risk=sell, entry_gate_15m=entry).model_dump()




@bp.post("/assessments/orders")
def preview(body: ManualBuy, service=Depends(get_risk_advisor)):
    return report(service, body.ledger_type, body.account_id,
                  body.model_dump(exclude={"ledger_type", "account_id"}))
