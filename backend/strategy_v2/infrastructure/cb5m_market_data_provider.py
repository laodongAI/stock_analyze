"""EastMoney paired 5m market-data adapter for CB5M Shadow candidates.

Vendor bar-end labels are retained as VENDOR_BAR_END_CANDIDATE. This adapter
never upgrades them to reviewed EXCHANGE_EVENT evidence and never creates risk,
calendar, mapping, or provider-approval evidence.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any

import pandas as pd


class CB5MMarketDataProvider:
    provider_contract_status = "UNVERIFIED"
    provider_contract_version = "eastmoney-5m-vendor-bar-end-candidate-v1"
    provider_evidence_id = None
    provider_id = "eastmoney"

    def __init__(self, vendor_provider: Any) -> None:
        self._vendor = vendor_provider

    @staticmethod
    def _code(value: str, field: str) -> str:
        code = str(value or "")
        if len(code) != 6 or not code.isdigit():
            raise ValueError(f"{field}_must_be_six_digits")
        return code

    @staticmethod
    def _event_time(value: Any) -> datetime:
        stamp = pd.Timestamp(value)
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("Asia/Shanghai")
        else:
            stamp = stamp.tz_convert("Asia/Shanghai")
        return stamp.to_pydatetime().astimezone(timezone.utc)

    @staticmethod
    def _rows(frame: Any, *, code: str, ingested_ts: datetime) -> list[dict[str, Any]]:
        if frame is None or not hasattr(frame, "iterrows"):
            raise ValueError("EASTMONEY_5M_FRAME_INVALID")
        required = {"datetime", "open", "high", "low", "close", "volume"}
        if not required.issubset(set(frame.columns)):
            raise ValueError("EASTMONEY_5M_FIELDS_MISSING")
        rows = []
        for _, raw in frame.tail(24).iterrows():
            event_ts = CB5MMarketDataProvider._event_time(raw["datetime"])
            values = {}
            for field in ("open", "high", "low", "close", "volume"):
                value = float(raw[field])
                if not pd.notna(value) or value < 0 or (field != "volume" and value <= 0):
                    raise ValueError(f"EASTMONEY_5M_{field.upper()}_INVALID")
                values[field] = value
            if values["high"] < max(values["open"], values["close"]) or values["low"] > min(values["open"], values["close"]) or values["high"] < values["low"]:
                raise ValueError("EASTMONEY_5M_OHLC_INCONSISTENT")
            # The upstream label is accepted only as a vendor candidate. A bar
            # is considered complete only after its labeled end time has passed.
            if event_ts > ingested_ts:
                continue
            rows.append({
                "symbol": code,
                "exchange_ts": event_ts.isoformat(),
                "ingested_ts": ingested_ts.isoformat(),
                "source_provider": "eastmoney",
                "source_batch_id": "",
                "provider_contract_version": CB5MMarketDataProvider.provider_contract_version,
                "provider_evidence_id": None,
                "provider_contract_status": "UNVERIFIED",
                "time_semantics": "VENDOR_BAR_END_CANDIDATE",
                "completed": True,
                "volume_source": "eastmoney_kline",
                "volume_unit": "hand",
                "volume_mode": "bar",
                "volume_period": "5m",
                **values,
            })
        if len(rows) < 24:
            raise ValueError("EASTMONEY_5M_WINDOW_INCOMPLETE")
        if any(right["exchange_ts"] <= left["exchange_ts"] for left, right in zip(rows, rows[1:])):
            raise ValueError("EASTMONEY_5M_TIME_ORDER_INVALID")
        return rows

    def load_bond_stock_bars(
        self, *, bond_code: str, underlying_code: str | None, limit: int = 24,
    ) -> dict[str, Any]:
        bond = self._code(bond_code, "bond_code")
        stock = self._code(underlying_code, "underlying_code") if underlying_code else None
        if stock is None:
            return {"bond_bars": [], "stock_bars": [], "source_batch_id": None}
        now = datetime.now(timezone.utc)
        beg = (now.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Shanghai")).date()).strftime("%Y%m%d")
        bond_frame = self._vendor.minute_window("bond", self._vendor.bond_symbol(bond), 5, beg, priority="normal")
        stock_frame = self._vendor.minute_window("stock", self._vendor.stock_symbol(stock), 5, beg, priority="normal")
        bond_rows = self._rows(bond_frame, code=bond, ingested_ts=now)[-max(24, min(int(limit), 240)):]
        stock_rows = self._rows(stock_frame, code=stock, ingested_ts=now)[-max(24, min(int(limit), 240)):]
        stock_by_time = {row["exchange_ts"]: row for row in stock_rows}
        if any(row["exchange_ts"] not in stock_by_time for row in bond_rows[-24:]):
            raise ValueError("UNDERLYING_5M_BAR_NOT_TIME_ALIGNED")
        bond_rows = bond_rows[-24:]
        stock_rows = [stock_by_time[row["exchange_ts"]] for row in bond_rows]
        material = "|".join(
            row["exchange_ts"] + ":" + str(row["close"])
            for row in bond_rows + stock_rows
        )
        batch_id = hashlib.sha256(material.encode("utf-8")).hexdigest()
        for row in bond_rows + stock_rows:
            row["source_batch_id"] = batch_id
        return {
            "bond_bars": bond_rows, "stock_bars": stock_rows,
            "source_batch_id": batch_id,
            "source_provider": "eastmoney",
            "contract_version": self.provider_contract_version,
            "time_semantics": "VENDOR_BAR_END_CANDIDATE",
            "provider_contract_status": "UNVERIFIED",
        }

    def load_completed_bars(self, *, symbol: str, timeframe: str, limit: int):
        if timeframe != "5m":
            raise ValueError("CB5M_PROVIDER_TIMEFRAME_MUST_BE_5M")
        raise ValueError("CB5M_PAIRED_BOND_AND_STOCK_REQUIRED")

    def load_risk_snapshot(self, *, symbol: str, as_of: datetime):
        return None

    def load_replay_context(self, task):
        return None


__all__ = ["CB5MMarketDataProvider"]
