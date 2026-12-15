"""Application orchestration for the four-panel bond/index/stock quote workspace."""
from __future__ import annotations

import time
from typing import Any

import pandas as pd


class QuadQuoteService:
    def __init__(
        self, *, fetch_comparison: Any, fetch_bond_spot: Any,
        bond_stock_mapping: Any, fetch_bond_kline_initial_page: Any,
        fetch_index_kline_initial_page: Any, fetch_stock_kline_initial_page: Any,
        fetch_stock_industry: Any, fetch_sector_daily: Any, match_sector: Any,
        fetch_attribution: Any, chart_payload: Any, index_states: Any,
        sig_params: Any, chart_pool: Any, max_bars_by_period: dict,
        quote_cache: Any, logger: Any,
    ) -> None:
        self._comparison = fetch_comparison
        self._bond_spot = fetch_bond_spot
        self._bond_stock_mapping = bond_stock_mapping
        self._bond_page = fetch_bond_kline_initial_page
        self._index_page = fetch_index_kline_initial_page
        self._stock_page = fetch_stock_kline_initial_page
        self._stock_industry = fetch_stock_industry
        self._sector_daily = fetch_sector_daily
        self._match_sector = match_sector
        self._attribution = fetch_attribution
        self._chart_payload = chart_payload
        self._index_states = index_states
        self._sig_params = sig_params
        self._chart_pool = chart_pool
        self._max_bars = dict(max_bars_by_period)
        self._quote_cache = quote_cache
        self._log = logger

    @staticmethod
    def _number(value):
        try:
            result = float(value)
            return None if pd.isna(result) else result
        except (TypeError, ValueError):
            return None

    def build(self, code: str, period: str) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            comparison = self._comparison().set_index("code")
            row = comparison.loc[code] if code in comparison.index else None
        except Exception:
            row = None
        self._log.info("[quad计时] comparison %.0fms", (time.perf_counter() - started) * 1000)
        info = {
            "code": code, "bond_name": None, "stock_code": None, "stock_name": None,
            "industry": None, "premium": None, "convert_value": None,
            "convert_price": None, "stock_chg": None, "stock_price": None,
            "bond_price": None, "bond_chg": None,
        }
        if row is not None:
            info.update({
                "bond_name": str(row["name"]), "stock_code": str(row["stock_code"]),
                "stock_name": str(row["stock_name"]),
                "premium": self._number(row["premium"]),
                "convert_value": self._number(row["convert_value"]),
                "convert_price": self._number(row["convert_price"]),
                "stock_chg": self._number(row["stock_chg"]),
                "stock_price": self._number(row["stock_price"]),
                "bond_price": self._number(row["price"]),
                "bond_chg": self._number(row["chg_pct"]),
            })
        if info["bond_price"] is None:
            try:
                spot = self._bond_spot()
                hit = spot[spot["code"] == code]
                if len(hit):
                    info["bond_price"] = float(hit["trade"].iloc[0])
                    info["bond_chg"] = float(hit["changepercent"].iloc[0])
            except Exception:
                pass
        if not info["stock_code"]:
            try:
                mapping = self._bond_stock_mapping(code)
                info["stock_code"] = mapping.get("stock_code")
                info["bond_name"] = info["bond_name"] or mapping.get("bond_name")
            except Exception:
                pass

        max_bars = self._max_bars.get(period, 800)
        started = time.perf_counter()

        def timed(name, callback):
            def wrapped():
                item_started = time.perf_counter()
                try:
                    return callback()
                finally:
                    self._log.info(
                        "[quad计时] %s %.0fms", name,
                        (time.perf_counter() - item_started) * 1000,
                    )
            return wrapped

        def info_extras():
            if info["stock_code"]:
                info["industry"] = self._stock_industry(info["stock_code"])
            info["sector"], info["sector_chg5"] = None, None
            if info["industry"]:
                try:
                    sector = self._sector_daily(info["industry"])
                    if len(sector) >= 6:
                        info["sector"] = self._match_sector(info["industry"])
                        info["sector_chg5"] = round(
                            float(sector["close"].iloc[-1] / sector["close"].iloc[-6] - 1) * 100,
                            2,
                        )
                except Exception:
                    pass
            try:
                info["attribution"] = self._attribution(
                    code, stock_code=info.get("stock_code"),
                )
            except Exception as exc:
                self._log.warning("归因计算失败 code=%s: %s", code, exc)
                info["attribution"] = {"ok": False, "reason": str(exc)[:80]}

        jobs = {
            "info_extras": timed("info_extras", info_extras),
            "market": timed("market", lambda: self._index_states(period)),
            "bond": timed("bond", lambda: self._chart_payload(
                self._bond_page(code, period, max_bars)[0],
                with_marks=True, period=period, max_bars=max_bars,
                sig_params_=self._sig_params(period),
                mkt_df=self._index_page("000001", period, 120)[0],
            )),
            "sh": timed("sh", lambda: self._chart_payload(
                self._index_page("000001", period, max_bars)[0], max_bars=max_bars,
            )),
            "cyb": timed("cyb", lambda: self._chart_payload(
                self._index_page("399006", period, max_bars)[0], max_bars=max_bars,
            )),
        }
        if info["stock_code"]:
            jobs["stock"] = timed("stock", lambda: self._chart_payload(
                self._stock_page(info["stock_code"], period, max_bars)[0],
                max_bars=max_bars,
            ))
        charts, errors, market = {}, {}, None
        futures = {key: self._chart_pool.submit(callback) for key, callback in jobs.items()}
        for key, future in futures.items():
            if key == "info_extras":
                try:
                    future.result()
                except Exception as exc:
                    self._log.warning("info 附加段失败 %s：%s", code, exc)
                continue
            try:
                result = future.result()
            except Exception as exc:
                if key == "market":
                    self._log.warning("大盘状态获取失败：%s", exc)
                    continue
                errors[key] = str(exc)[:120]
                continue
            if key == "market":
                market = result
            else:
                charts[key] = result
        self._log.info(
            "[quad计时] %s %s 并行构建总计 %.0fms", code, period,
            (time.perf_counter() - started) * 1000,
        )
        return {
            "info": info, "period": period, "charts": charts, "errors": errors,
            "market": market if market is not None else {},
            "trading": self._quote_cache.is_trading_time(),
        }


__all__ = ["QuadQuoteService"]
