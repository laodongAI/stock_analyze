"""Authenticated, read-only risk reports and manual paper sizing."""
from decimal import Decimal
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Path, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.responses import err
from application.services.risk_advisor import RiskAccountNotFound
from app.dependencies import get_risk_advisor, get_structure_query

Ledger = Literal["manual_paper", "v2_paper", "live_account"]


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


bp = APIRouter(prefix="/api/v1/risk", dependencies=[Depends(no_cache)])


@bp.get("/structure/{asset}/{code}")
def structure(asset: Literal["bond", "stock"], code: str = Path(pattern=r"^[0-9]{6}$"),
              query=Depends(get_structure_query)):
    try:
        return query(asset, code)
    except (sqlite3.Error, ValueError, TypeError):
        return err("无法获取有效的收盘行情，请核对代码、资产类别和本地行情库", 409)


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
