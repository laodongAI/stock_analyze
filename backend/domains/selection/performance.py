"""Pure post-selection forward-performance calculations."""
from __future__ import annotations

from typing import Any

import pandas as pd


def forward_performance_from_frame(
    daily: pd.DataFrame | None, base_price: float, as_of: str,
) -> dict[str, Any]:
    """Evaluate completed daily bars strictly after the selection timestamp's date."""
    if base_price <= 0:
        return {"state": "invalid_base_price", "horizons": {}}
    if daily is None or daily.empty or "date" not in daily.columns:
        return {"state": "no_daily_data", "horizons": {}}
    frame = daily.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = frame.dropna(subset=["date"]).sort_values("date")
    selection_date = pd.Timestamp(as_of).date()
    frame = frame[frame["date"].dt.date > selection_date].reset_index(drop=True)
    horizons: dict[str, Any] = {}
    for days in (1, 3, 5):
        key = f"{days}d"
        window = frame.head(days)
        if len(window) < days:
            horizons[key] = {
                "state": "pending", "available_days": int(len(window)),
                "required_days": days, "close_return_pct": None,
                "max_return_pct": None, "min_return_pct": None,
            }
            continue
        required_columns = {"close", "high", "low"}
        if not required_columns.issubset(window.columns):
            horizons[key] = {
                "state": "incomplete_data", "available_days": int(len(window)),
                "required_days": days, "close_return_pct": None,
                "max_return_pct": None, "min_return_pct": None,
            }
            continue
        closes = pd.to_numeric(window["close"], errors="coerce").dropna()
        highs = pd.to_numeric(window["high"], errors="coerce").dropna()
        lows = pd.to_numeric(window["low"], errors="coerce").dropna()
        if len(closes) < days or len(highs) < days or len(lows) < days:
            horizons[key] = {
                "state": "incomplete_data", "available_days": int(len(window)),
                "required_days": days, "close_return_pct": None,
                "max_return_pct": None, "min_return_pct": None,
            }
            continue
        horizons[key] = {
            "state": "ready", "available_days": days, "required_days": days,
            "start_date": str(window["date"].iloc[0].date()),
            "end_date": str(window["date"].iloc[-1].date()),
            "close_return_pct": round(
                (float(closes.iloc[-1]) / base_price - 1) * 100, 4,
            ),
            "max_return_pct": round(
                (float(highs.max()) / base_price - 1) * 100, 4,
            ),
            "min_return_pct": round(
                (float(lows.min()) / base_price - 1) * 100, 4,
            ),
        }
    return {
        "state": "ready" if any(
            item.get("state") == "ready" for item in horizons.values()
        ) else "pending",
        "horizons": horizons,
    }


__all__ = ["forward_performance_from_frame"]
