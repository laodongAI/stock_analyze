# -*- coding: utf-8 -*-
"""实盘模拟10只可转债监控池API。"""
from fastapi import APIRouter, Body

from server.responses import err
from stock_analysis import paper_watchlist, bonds
from stock_analysis.log import get_logger

bp = APIRouter()
log = get_logger("api.paper_watchlist")


@bp.get("/api/strategy/fusion/paper/watchlist")
def get_paper_watchlist():
    try:
        return paper_watchlist.list_watchlist()
    except Exception:
        log.exception("模拟监控池查询失败")
        return err("模拟监控池查询失败，详情见服务端日志", 500)


@bp.post("/api/strategy/fusion/paper/watchlist/auto-select")
def auto_select_paper_watchlist():
    """返回可解释的10只候选建议，不自动覆盖用户当前监控池。"""
    try:
        import pandas as pd
        spot = bonds.fetch_bond_spot()
        if spot is not None and not spot.empty:
            spot = spot.copy()
            if "price" not in spot.columns and "trade" in spot.columns:
                spot = spot.rename(columns={"trade": "price"})
            if "chg_pct" not in spot.columns and "changepercent" in spot.columns:
                spot = spot.rename(columns={"changepercent": "chg_pct"})
            if "code" in spot.columns:
                spot["code"] = spot["code"].astype(str)
            required = {"premium", "stock_code", "stock_chg"}
            if not required.issubset(spot.columns):
                comparison = bonds.fetch_comparison()
                if comparison is not None and not comparison.empty and "code" in comparison.columns:
                    comparison = comparison.copy()
                    comparison["code"] = comparison["code"].astype(str)
                    extra = [field for field in ("code", "premium", "stock_code", "stock_chg")
                             if field in comparison.columns]
                    spot = spot.merge(
                        comparison[extra].drop_duplicates("code", keep="last"),
                        on="code", how="left", suffixes=("", "_comparison"),
                    )
        return paper_watchlist.rank_watchlist_candidates(spot)
    except Exception as exc:
        log.exception("模拟监控池智能筛选失败")
        return err(f"模拟监控池智能筛选失败：{exc}", 500)


@bp.get("/api/strategy/fusion/paper/watchlist/history")
def get_paper_watchlist_history(limit: int = 30):
    try:
        return paper_watchlist.list_watchlist_history(limit)
    except Exception:
        log.exception("模拟监控池历史快照查询失败")
        return err("模拟监控池历史快照查询失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/watchlist/history/review")
def review_paper_watchlist_history(limit: int = 20, candidate_limit: int = 30):
    try:
        return paper_watchlist.review_watchlist_history(limit, candidate_limit)
    except Exception:
        log.exception("智能选债滚动复盘失败")
        return err("智能选债滚动复盘失败，详情见服务端日志", 500)


@bp.get("/api/strategy/fusion/paper/watchlist/history/{run_id}/review")
def review_paper_watchlist_run(run_id: str):
    try:
        return paper_watchlist.review_watchlist_run(run_id)
    except ValueError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("模拟选债快照复盘失败")
        return err("模拟选债快照复盘失败，详情见服务端日志", 500)


@bp.put("/api/strategy/fusion/paper/watchlist")
def put_paper_watchlist(body: dict = Body(...)):
    try:
        codes = body.get("codes")
        if not isinstance(codes, list):
            return err("codes必须是数组")
        items = body.get("items") or []
        if not isinstance(items, list):
            return err("items必须是数组")
        return paper_watchlist.replace_watchlist(
            codes, items=items, rule_version=body.get("rule_version"),
            as_of=body.get("as_of"),
        )
    except (TypeError, ValueError) as exc:
        return err(str(exc))
    except Exception:
        log.exception("模拟监控池保存失败")
        return err("模拟监控池保存失败，详情见服务端日志", 500)
