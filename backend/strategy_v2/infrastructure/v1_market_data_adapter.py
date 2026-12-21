"""Read-only adapter for the V1 SQLite market-data tables.

This module never imports stock_analysis.store (whose connection initializer can
create/migrate tables). It opens the V1 database in SQLite read-only mode.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from typing import Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar, IndicatorRequest
from backend.strategy_v2.application.execution_model import ExecutionBar
from backend.strategy_v2.infrastructure.v1_execution_constraints import V1ExecutionConstraintProvider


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
    def __init__(self, database_path: str = "data_cache/store.db", *,
                 minute_label: str = "open") -> None:
        if minute_label not in {"open", "close"}:
            raise ValueError("minute_label must be open or close")
        self.minute_label = minute_label
        self.database_path = str(Path(database_path).expanduser().resolve())
        self._indicator_request_cache: dict[tuple, IndicatorRequest] = {}

    def _connect(self) -> sqlite3.Connection:
        if not Path(self.database_path).is_file():
            raise FileNotFoundError(f"V1 market database not found: {self.database_path}")
        uri = Path(self.database_path).as_uri() + "?mode=ro"
        return connect_sqlite(uri, uri=True, timeout=10, query_only=True)

    @staticmethod
    def _aware(value: datetime | None, *, default: datetime | None = None) -> datetime:
        result = value or default
        if result is None or result.tzinfo is None:
            raise ValueError("market-data query timestamps must be timezone-aware")
        return result.astimezone(EXCHANGE_TZ)

    @staticmethod
    def _to_bar(timestamp: datetime, row: sqlite3.Row) -> Bar:
        try:
            values = tuple(float(row[key]) for key in ("open", "high", "low", "close", "volume"))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("V1 market row contains non-numeric OHLCV values") from exc
        opn, high, low, close, volume = values
        if not all(math.isfinite(value) for value in values):
            raise ValueError("V1 market row contains non-finite OHLCV values")
        if any(value <= 0 for value in (opn, high, low, close)):
            raise ValueError("V1 market row contains non-positive OHLC prices")
        if high < max(opn, close, low) or low > min(opn, close, high):
            raise ValueError("V1 market row contains inconsistent OHLC range")
        if volume < 0:
            raise ValueError("V1 market row contains negative volume")
        return Bar(timestamp, opn, high, low, close, volume, True)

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
        if asset not in {"bond", "stock", "index", "sector"} or not code:
            raise ValueError("asset must be bond/stock/index/sector and code is required")
        as_of_local = self._aware(as_of)
        start_local = self._aware(start) if start is not None else None
        limit = max(1, min(int(limit), 20000))
        if timeframe in {"1d", "daily"}:
            clauses = ["asset=?", "code=?", "date<=?"]
            params: list = [asset, str(code), as_of_local.date().isoformat()]
            if start_local is not None:
                clauses.append("date>=?")
                params.append(start_local.date().isoformat())
            params.append(limit)
            with closing(self._connect()) as db:
                rows = db.execute("SELECT date,open,high,low,close,volume FROM daily_bar WHERE "
                    + " AND ".join(clauses) + " ORDER BY date DESC LIMIT ?", tuple(params)).fetchall()
            raw = list(reversed(rows))
            bars = []
            for row in raw:
                day = datetime.fromisoformat(str(row["date"])[:10]).replace(
                    hour=15, minute=0, second=0, tzinfo=EXCHANGE_TZ)
                if day > as_of_local or (start_local and day < start_local):
                    continue
                bars.append(self._to_bar(day, row))
            metadata: dict[str, str] = {}
            revision_rows = [[str(r["date"]), r["open"], r["high"], r["low"], r["close"], r["volume"]]
                             for r in raw if datetime.fromisoformat(str(r["date"])[:10]).replace(
                                 hour=15, tzinfo=EXCHANGE_TZ) <= as_of_local]
        else:
            if timeframe not in _PERIODS:
                raise ValueError(f"unsupported V1 timeframe: {timeframe}")
            period = _PERIODS[timeframe]
            minutes = int(period)
            clauses = ["asset=?", "code=?", "period=?", "substr(dt,1,10)<=?"]
            params = [asset, str(code), period, as_of_local.date().isoformat()]
            if start_local is not None:
                clauses.append("substr(dt,1,10)>=?")
                params.append(start_local.date().isoformat())
            params.append(limit)
            with closing(self._connect()) as db:
                rows = db.execute("""SELECT dt,open,high,low,close,volume,
                    volume_source,volume_unit,volume_mode,volume_period
                    FROM minute_bar WHERE """ + " AND ".join(clauses)
                    + " ORDER BY dt DESC LIMIT ?", tuple(params)).fetchall()
            raw = list(reversed(rows))
            metadata = {}
            bars = []
            revision_rows = []
            included_rows = []
            parsed_rows = []
            for row in raw:
                label = datetime.fromisoformat(str(row["dt"]))
                if label.tzinfo is None:
                    label = label.replace(tzinfo=EXCHANGE_TZ)
                else:
                    label = label.astimezone(EXCHANGE_TZ)
                close_time = label if self.minute_label == "close" else label + timedelta(minutes=minutes)
                if close_time > as_of_local or (start_local and close_time < start_local):
                    continue
                parsed_rows.append((close_time, row))
            parsed_rows.sort(key=lambda item: item[0])
            for close_time, row in parsed_rows:
                bars.append(self._to_bar(close_time, row))
                included_rows.append(row)
                revision_rows.append([row["dt"], row["open"], row["high"], row["low"], row["close"],
                    row["volume"], row["volume_source"], row["volume_unit"],
                    row["volume_mode"], row["volume_period"]])
            metadata = self._volume_metadata(included_rows, period)
        if any(bars[i].timestamp >= bars[i + 1].timestamp for i in range(len(bars) - 1)):
            raise ValueError("V1 market bars contain duplicate or unordered timestamps")
        revision = sha256(json.dumps(revision_rows, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
        return LoadedMarketBars(asset, str(code), timeframe, tuple(bars), revision, metadata)


    def load_many(self, *, asset: str, codes: Sequence[str], timeframe: str,
                  as_of: datetime, start: datetime | None = None,
                  limit: int = 5000) -> dict[str, LoadedMarketBars]:
        """Read many symbols with one SQL query per asset/timeframe.

        The returned revision is computed independently for each symbol from
        exactly the rows included in its completed-Bar history.
        """
        unique_codes = tuple(sorted({str(code).strip() for code in codes if str(code).strip()}))
        if asset not in {"bond", "stock", "index", "sector"} or not unique_codes:
            raise ValueError("batch market query requires asset and symbols")
        as_of_local = self._aware(as_of)
        start_local = self._aware(start) if start is not None else None
        limit = max(1, min(int(limit), 20000))
        placeholders = ",".join("?" for _ in unique_codes)
        grouped: dict[str, list[tuple[datetime, sqlite3.Row]]] = {code: [] for code in unique_codes}
        with closing(self._connect()) as db:
            if timeframe in {"1d", "daily"}:
                clauses = [f"code IN ({placeholders})", "asset=?", "date<=?"]
                params: list = [*unique_codes, asset, as_of_local.date().isoformat()]
                if start_local is not None:
                    clauses.append("date>=?")
                    params.append(start_local.date().isoformat())
                rows = db.execute(
                    "SELECT code,date,open,high,low,close,volume FROM daily_bar WHERE "
                    + " AND ".join(clauses) + " ORDER BY code,date DESC",
                    tuple(params),
                ).fetchall()
                counts: dict[str, int] = {}
                for row in rows:
                    code = str(row["code"])
                    if counts.get(code, 0) >= limit:
                        continue
                    stamp = datetime.fromisoformat(str(row["date"])[:10]).replace(
                        hour=15, minute=0, second=0, tzinfo=EXCHANGE_TZ)
                    if stamp <= as_of_local and (start_local is None or stamp >= start_local):
                        grouped[code].append((stamp, row))
                        counts[code] = counts.get(code, 0) + 1
            else:
                if timeframe not in _PERIODS:
                    raise ValueError(f"unsupported V1 timeframe: {timeframe}")
                period = _PERIODS[timeframe]
                minutes = int(period)
                clauses = [f"code IN ({placeholders})", "asset=?", "period=?",
                           "substr(dt,1,10)<=?"]
                params = [*unique_codes, asset, period, as_of_local.date().isoformat()]
                if start_local is not None:
                    clauses.append("substr(dt,1,10)>=?")
                    params.append(start_local.date().isoformat())
                rows = db.execute(
                    """SELECT code,dt,open,high,low,close,volume,volume_source,
                       volume_unit,volume_mode,volume_period FROM minute_bar WHERE """
                    + " AND ".join(clauses) + " ORDER BY code,dt DESC", tuple(params),
                ).fetchall()
                counts: dict[str, int] = {}
                for row in rows:
                    code = str(row["code"])
                    if counts.get(code, 0) >= limit:
                        continue
                    label = datetime.fromisoformat(str(row["dt"]))
                    label = label.replace(tzinfo=EXCHANGE_TZ) if label.tzinfo is None else label.astimezone(EXCHANGE_TZ)
                    close_time = label if self.minute_label == "close" else label + timedelta(minutes=minutes)
                    if close_time <= as_of_local and (start_local is None or close_time >= start_local):
                        grouped[code].append((close_time, row))
                        counts[code] = counts.get(code, 0) + 1

        result: dict[str, LoadedMarketBars] = {}
        for code, pairs in grouped.items():
            pairs.sort(key=lambda item: item[0])
            bars = tuple(self._to_bar(stamp, row) for stamp, row in pairs)
            if any(bars[i].timestamp >= bars[i + 1].timestamp for i in range(len(bars) - 1)):
                raise ValueError(f"V1 market bars contain duplicate or unordered timestamps: {asset}:{code}:{timeframe}")
            rows_for_revision = []
            for _, row in pairs:
                if timeframe in {"1d", "daily"}:
                    rows_for_revision.append([str(row["date"]), row["open"], row["high"],
                                              row["low"], row["close"], row["volume"]])
                else:
                    rows_for_revision.append([row["dt"], row["open"], row["high"], row["low"],
                                              row["close"], row["volume"], row["volume_source"],
                                              row["volume_unit"], row["volume_mode"], row["volume_period"]])
            revision = sha256(json.dumps(
                rows_for_revision, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()).hexdigest()
            metadata = {} if timeframe in {"1d", "daily"} else self._volume_metadata(
                [row for _, row in pairs], _PERIODS[timeframe])
            result[code] = LoadedMarketBars(
                asset, code, timeframe, bars, revision, metadata,
            )
        return result

    def indicator_requests(self, *, asset: str, codes: Sequence[str], timeframe: str,
                           as_of: datetime, start: datetime | None = None,
                           limit: int = 5000) -> dict[str, IndicatorRequest]:
        """Build per-symbol indicator requests from a shared batch database read."""
        loaded = self.load_many(asset=asset, codes=codes, timeframe=timeframe,
                                as_of=as_of, start=start, limit=limit)
        market = "CB" if asset == "bond" else "CN"
        return {
            code: IndicatorRequest(
                symbol=code, market=market, timeframe=timeframe, bars=item.bars,
                as_of=as_of, source=item.source, source_revision=item.source_revision,
                price_basis=item.price_basis, volume_metadata=item.volume_metadata,
            )
            for code, item in loaded.items()
        }

    def prefetch_indicator_requests(self, *, asset: str, codes: Sequence[str],
                                    timeframes: Sequence[str], as_of: datetime,
                                    limit: int = 5000) -> None:
        """Prime revision-scoped request cache with one SQL read per asset/period."""
        market = "CB" if asset == "bond" else "CN"
        for timeframe in tuple(timeframes):
            batch = self.load_many(
                asset=asset, codes=codes, timeframe=timeframe, as_of=as_of, limit=limit,
            )
            for code, item in batch.items():
                key = (asset, code, timeframe, as_of.isoformat(), None, int(limit))
                self._indicator_request_cache[key] = IndicatorRequest(
                    symbol=code, market=market, timeframe=timeframe, bars=item.bars,
                    as_of=as_of, source=item.source, source_revision=item.source_revision,
                    price_basis=item.price_basis, volume_metadata=item.volume_metadata,
                )

    def indicator_request(self, *, asset: str, code: str, timeframe: str,
                          as_of: datetime, start: datetime | None = None,
                          limit: int = 5000) -> IndicatorRequest:
        key = (asset, str(code), timeframe, as_of.isoformat(),
               start.isoformat() if start is not None else None, int(limit))
        cached = self._indicator_request_cache.get(key)
        if cached is not None:
            return cached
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
        trusted_volume = bool(loaded.volume_metadata)
        constraints = V1ExecutionConstraintProvider(self.database_path)
        if timeframe in {"1d", "daily"}:
            return tuple(ExecutionBar(
                bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume,
                bar.is_closed, False, None, None, trusted_volume, False, False,
                volume_unit=loaded.volume_metadata.get("unit", "unknown"),
                volume_multiplier=10 if loaded.volume_metadata.get("unit") == "手" else 1,
            ) for bar in loaded.bars)
        result = []
        for bar in loaded.bars:
            bar_open_time = bar.timestamp - timedelta(minutes=int(_PERIODS[timeframe]))
            open_rule = constraints.for_timestamp(code=code, timestamp=bar_open_time)
            close_rule = constraints.for_timestamp(code=code, timestamp=bar.timestamp)
            status_trusted = open_rule.status_trusted and close_rule.status_trusted
            limits_trusted = (open_rule.limits_trusted and close_rule.limits_trusted
                              and open_rule.limit_up == close_rule.limit_up
                              and open_rule.limit_down == close_rule.limit_down)
            is_suspended = open_rule.is_suspended or close_rule.is_suspended
            result.append(ExecutionBar(
                bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume,
                bar.is_closed, is_suspended, open_rule.limit_up, open_rule.limit_down,
                trusted_volume, status_trusted, limits_trusted,
                volume_unit=loaded.volume_metadata.get("unit", "unknown"),
                volume_multiplier=10 if loaded.volume_metadata.get("unit") == "手" else 1,
                bar_open_timestamp=bar_open_time,
            ))
        return tuple(result)
