# -*- coding: utf-8 -*-
"""手动模拟交易委托API。"""
from fastapi import APIRouter, Body, Query, Depends
from api.responses import err
from api.v1.helpers import code_error
from app.dependencies import get_manual_paper_matching_service, get_manual_paper_ledger_repository
from stock_analysis.log import get_logger

bp=APIRouter()
log=get_logger("api.manual_paper")


@bp.get("/api/strategy/fusion/manual/orders")
def manual_orders(
    account_id: str | None = None,
    limit: int = Query(default=200,ge=1,le=500),
    ledger_repository = Depends(get_manual_paper_ledger_repository),
):
    try: return ledger_repository.list_orders(account_id,limit)
    except Exception:
        log.exception("手动模拟委托查询失败")
        return err("手动模拟委托查询失败，详情见服务端日志",500)


@bp.get("/api/strategy/fusion/manual/fills")
def manual_fills(
    account_id: str | None = None,
    limit: int = Query(default=200,ge=1,le=500),
    ledger_repository = Depends(get_manual_paper_ledger_repository),
):
    try: return ledger_repository.list_fills(account_id,limit)
    except Exception:
        log.exception("手动模拟成交查询失败")
        return err("手动模拟成交查询失败，详情见服务端日志",500)


@bp.post("/api/strategy/fusion/manual/orders")
def manual_order_create(
    body: dict = Body(...),
    ledger_repository = Depends(get_manual_paper_ledger_repository),
):
    try:
        code=str(body.get("code","")).strip()
        message=code_error(code)
        if message: return err(message)
        return ledger_repository.create_order(
            str(body.get("account_id","")),code,str(body.get("side","")),
            body.get("limit_price"),body.get("quantity"),
            str(body.get("signal_at","")),str(body.get("expires_at","")),
            str(body.get("reason","")),
            body.get("stop_price"))
    except (TypeError,ValueError) as exc: return err(str(exc))
    except Exception:
        log.exception("手动模拟委托创建失败")
        return err("手动模拟委托创建失败，详情见服务端日志",500)


@bp.post("/api/strategy/fusion/manual/orders/{order_id}/cancel")
def manual_order_cancel(
    order_id: str,
    ledger_repository = Depends(get_manual_paper_ledger_repository),
):
    try: return ledger_repository.cancel_order(order_id)
    except ValueError as exc: return err(str(exc))
    except Exception:
        log.exception("手动模拟委托撤销失败 order_id=%s",order_id)
        return err("手动模拟委托撤销失败，详情见服务端日志",500)


@bp.post("/api/strategy/fusion/manual/orders/match")
def manual_order_match(
    body: dict = Body(default={}),
    matching_service = Depends(get_manual_paper_matching_service),
):
    """通过 Application 撮合用例使用服务端本地分钟Bar，不接受客户端伪造OHLC数据。"""
    try:
        return matching_service.match_pending(
            str(body.get("account_id") or "") or None,
            str(body.get("period","15")),
            float(body.get("max_participation",0.05)))
    except (TypeError,ValueError) as exc: return err(str(exc))
    except Exception:
        log.exception("手动模拟委托撮合失败")
        return err("手动模拟委托撮合失败，详情见服务端日志",500)



@bp.post("/api/strategy/fusion/manual/stop-events/{event_id}/ack")
def manual_stop_event_ack(
    event_id: str,
    account_id: str = Query(..., min_length=1),
    ledger_repository = Depends(get_manual_paper_ledger_repository),
):
    """Acknowledge a durable stop-trigger event after the consumer has processed it."""
    try:
        acknowledged = ledger_repository.acknowledge_manual_stop_event(
            event_id, account_id=account_id,
        )
        return {"event_id": event_id, "acknowledged": bool(acknowledged)}
    except Exception:
        log.exception("手动模拟止损事件确认失败 event_id=%s", event_id)
        return err("手动模拟止损事件确认失败，详情见服务端日志", 500)
