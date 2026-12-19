"""HTTP router composition. Business behavior remains in existing routers for P1."""
from fastapi import FastAPI


def include_routers(app: FastAPI) -> None:
    """Register every existing router without changing prefixes or contracts."""
    from api.v1.routers import (
        backtest, client, em, favorites_backtest, manual_paper, ops, risk,
        paper_methods, paper_reports, paper_watchlist, quotes, strength_scan,
        strategy_sets, trade,
    )
    from api.v1.routers.strategy_v2 import bp as strategy_v2_bp

    for router in (
        quotes.bp, backtest.bp, favorites_backtest.bp, manual_paper.bp,
        paper_watchlist.bp, paper_reports.bp, paper_methods.bp,
        strength_scan.bp, strategy_sets.bp, strategy_v2_bp, trade.bp,
        em.bp, client.bp, ops.bp, risk.bp,
    ):
        app.include_router(router)
