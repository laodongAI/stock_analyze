"""Read-only adapter for the V1 SQLite market-data tables.

This module never imports stock_analysis.store (whose connection initializer can
create/migrate tables). It opens the V1 database in SQLite read-only mode.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar, IndicatorRequest
from backend.strategy_v2.application.execution_model import ExecutionBar


EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
_PERIODS = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "60m": "60"}
_TRUSTED_VOLUME_SOURCES = {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}


@dataclass(frozen=True, slots=True)
class LoadedMarketBars:
    asset: str
    code: str
    timeframe: str
    bars: tuple[Bar, ...]
    source_revision: str
    volume_metadata: dict[str, str]
    source: str = "v1_sqlite_read_only"
    price_basis: str = "raw"


class V1SQLiteMarketDataAdapter:
    def __init__(self, database_path: str = "data_cache/store.db") -> None:
        self.database_path = str(Path(database_path).expanduser().resolve())

    def _connect(self) -> sqlite3.Connection:
        if not Path(self.database_path).is_file():
            raise FileNotFoundError(f"V1 market database not found: {self.database_path}")
        uri = Path(self.database_path).as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection

    @staticmethod
    def _aware(value: datetime | None, *, default: datetime | None = None) -> datetime:
        result = value or default
        if result is None or result.tzinfo is None:
            raise ValueError("market-data query timestamps must be timezone-aware")
        return result.astimezone(EXCHANGE_TZ)

    @staticmethod
    def _volume_metadata(rows: Sequence[sqlite3.Row], expected_period: str) -> dict[str, str]:
        values = {
            (
                str(row["volume_source"] or ""), str(row["volume_unit"] or ""),
                str(row["volume_mode"] or ""), str(row["volume_period"] or ""),
            )
            for row in rows
        }
        if len(values) != 1:
            return {}
        source, unit, mode, period = next(iter(values))
        if source not in _TRUSTED_VOLUME_SOURCES or unit != "手" or mode != "per_bar" or period != expected_period:
            return {}
        return {"source": source, "unit": unit, "mode": mode, "period": period}

    def load(self, *, asset: str, code: str, timeframe: str,
             as_of: datetime, start: datetime | None = None,
             limit: int = 5000) -> LoadedMarketBars:
        if asset not in {"bond", "stock"} or not code:
            raise ValueError("asset must be bond/stock and code is required")
        as_of_local = self._aware(as_of)
        start_local = self._aware(start) if start is not None else None
        limit = max(1, min(int(limit), 20000))
        if timeframe in {"1d", "daily"}:
            with self._connect() as db:
                rows = db.execute("""SELECT date,open,high,low,close,volume
                    FROM daily_bar WHERE asset=? AND code=? ORDER BY date DESC LIMIT ?""",
                    (asset, str(code), limit)).fetchall()
            raw = list(reversed(rows))
            bars = []
            for row in raw:
                day = datetime.fromisoformat(str(row["date"])[:10]).replace(
                    hour=15, minute=0, second=0, tzinfo=EXCHANGE_TZ)
                if day > as_of_local or (start_local and day < start_local):
                    continue
                bars.append(Bar(day, float(row["open"]), float(row["high"]), float(row["low"]),
                                float(row["close"]), float(row["volume"]), True))
            metadata: dict[str, str] = {}
            revision_rows = [[str(r["date"]), r["open"], r["high"], r["low"], r["close"], r["volume"]]
                             for r in raw if datetime.fromisoformat(str(r["date"])[:10]).replace(
                                 hour=15, tzinfo=EXCHANGE_TZ) <= as_of_local]
        else:
            if timeframe not in _PERIODS:
                raise ValueError(f"unsupported V1 timeframe: {timeframe}")
            period = _PERIODS[timeframe]
            with self._connect() as db:
                rows = db.execute("""SELECT dt,open,high,low,close,volume,
                    volume_source,volume_unit,volume_mode,volume_period
                    FROM minute_bar WHERE asset=? AND code=? AND period=?
                    ORDER BY dt DESC LIMIT ?""",
                    (asset, str(code), period, limit)).fetchall()
            raw = list(reversed(rows))
            metadata = self._volume_metadata(raw, period)
            minutes = int(period)
            bars = []
            revision_rows = []
            for row in raw:
                label = datetime.fromisoformat(str(row["dt"])).replace(tzinfo=EXCHANGE_TZ)
                close_time = label + timedelta(minutes=minutes)
                if close_time > as_of_local or (start_local and close_time < start_local):
                    continue
                bars.append(Bar(close_time, float(row["open"]), float(row["high"]),
                                float(row["low"]), float(row["close"]), float(row["volume"]), True))
                revision_rows.append([row["dt"], row["open"], row["high"], row["low"], row["close"],
                    row["volume"], row["volume_source"], row["volume_unit"],
                    row["volume_mode"], row["volume_period"]])
        if any(bars[i].timestamp >= bars[i + 1].timestamp for i in range(len(bars) - 1)):
            raise ValueError("V1 market bars contain duplicate or unordered timestamps")
        revision = sha256(json.dumps(revision_rows, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
        return LoadedMarketBars(asset, str(code), timeframe, tuple(bars), revision, metadata)

    def indicator_request(self, *, asset: str, code: str, timeframe: str,
                          as_of: datetime, start: datetime | None = None,
                          limit: int = 5000) -> IndicatorRequest:
        loaded = self.load(asset=asset, code=code, timeframe=timeframe,
                           as_of=as_of, start=start, limit=limit)
        market = "CB" if asset == "bond" else "CN"
        return IndicatorRequest(
            symbol=code, market=market, timeframe=timeframe, bars=loaded.bars,
            as_of=as_of, source=loaded.source, source_revision=loaded.source_revision,
            price_basis=loaded.price_basis, volume_metadata=loaded.volume_metadata,
        )

    def execution_bars(self, *, asset: str, code: str, timeframe: str,
                       as_of: datetime, start: datetime | None = None,
                       limit: int = 5000) -> tuple[ExecutionBar, ...]:
        loaded = self.load(asset=asset, code=code, timeframe=timeframe,
                           as_of=as_of, start=start, limit=limit)
        trusted = bool(loaded.volume_metadata)
        with self._connect() as db:
            if timeframe in {"1d", "daily"}:
                rows = db.execute("""SELECT date,open,high,low,close,volume FROM daily_bar
                    WHERE asset=? AND code=? ORDER BY date DESC LIMIT ?""",
                    (asset, str(code), max(1, min(int(limit), 20000)))).fetchall()
                row_by_time = {
                    datetime.fromisoformat(str(row["date"])[:10]).replace(
                        hour=15, tzinfo=EXCHANGE_TZ): row for row in rows
                }
                return tuple(ExecutionBar(
                    bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume,
                    bar.is_closed, False, None, None, False,
                ) for bar in loaded.bars)
            period = _PERIODS[timeframe]
            rows = db.execute("""SELECT dt FROM minute_bar
                WHERE asset=? AND code=? AND period=? ORDER BY dt DESC LIMIT ?""",
                (asset, str(code), period, max(1, min(int(limit), 20000)))).fetchall()
        return tuple(ExecutionBar(
            bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume,
            bar.is_closed, False, None, None, trusted,
        ) for bar in loaded.bars)
