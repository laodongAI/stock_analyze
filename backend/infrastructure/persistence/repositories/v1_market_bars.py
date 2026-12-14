"""SQLite repositories for V1 daily and minute market bars."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pandas as pd


MINUTE_RETAIN_DAYS = {"1": 5, "5": 30, "15": 30, "30": 30, "60": 120}


class SQLiteV1MarketBarRepository:
    """Persistence adapter for the existing V1 daily_bar and minute_bar tables."""

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connection_factory = connection_factory

    def merge_daily(self, asset: str, code: str, frame: pd.DataFrame) -> None:
        if frame.empty:
            return
        rows = [
            (asset, code, day.strftime("%Y-%m-%d"), float(row["open"]),
             float(row["high"]), float(row["low"]), float(row["close"]),
             float(row["volume"]))
            for _, row in frame.iterrows() for day in [pd.Timestamp(row["date"])]
        ]
        with self._connection_factory() as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO daily_bar VALUES (?,?,?,?,?,?,?,?)", rows
            )

    def load_daily(self, asset: str, code: str) -> pd.DataFrame:
        frame = pd.read_sql_query(
            "SELECT date,open,close,high,low,volume FROM daily_bar "
            "WHERE asset=? AND code=? ORDER BY date",
            self._connection_factory(), params=(asset, code),
        )
        if frame.empty:
            return frame
        frame["date"] = pd.to_datetime(frame["date"])
        return frame

    def load_minute_page(
        self, asset: str, code: str, period: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        limit = max(1, min(int(limit), 20000))
        clauses = ["asset=?", "code=?", "period=?"]
        params: list = [str(asset), str(code), str(period)]
        if before:
            clauses.append("dt<=?" if inclusive else "dt<?")
            params.append(str(before))
        params.append(limit)
        sql = (
            "SELECT dt,open,high,low,close,volume,volume_source,volume_unit,"
            "volume_mode,volume_period FROM minute_bar WHERE "
            + " AND ".join(clauses) + " ORDER BY dt DESC LIMIT ?"
        )
        frame = pd.read_sql_query(
            sql, self._connection_factory(), params=tuple(params)
        )
        if frame.empty:
            return frame
        frame = frame.iloc[::-1].reset_index(drop=True).rename(columns={"dt": "datetime"})
        frame["datetime"] = pd.to_datetime(frame["datetime"])
        frame["date"] = frame["datetime"].dt.normalize()
        return frame

    def load_daily_page(
        self, asset: str, code: str, before: str | None = None,
        limit: int = 501, inclusive: bool = False,
    ) -> pd.DataFrame:
        limit = max(1, min(int(limit), 10000))
        clauses = ["asset=?", "code=?"]
        params: list = [str(asset), str(code)]
        if before:
            clauses.append("date<=?" if inclusive else "date<?")
            params.append(str(before)[:10])
        params.append(limit)
        sql = (
            "SELECT date,open,high,low,close,volume FROM daily_bar WHERE "
            + " AND ".join(clauses) + " ORDER BY date DESC LIMIT ?"
        )
        frame = pd.read_sql_query(
            sql, self._connection_factory(), params=tuple(params)
        )
        if frame.empty:
            return frame
        frame = frame.iloc[::-1].reset_index(drop=True)
        frame["date"] = pd.to_datetime(frame["date"])
        return frame

    def merge_minute(
        self, asset: str, code: str, period: str, frame: pd.DataFrame,
        volume_metadata: dict | None = None,
    ) -> None:
        if frame.empty:
            return
        metadata = volume_metadata or {}
        source = metadata.get("source")
        unit = metadata.get("unit")
        mode = metadata.get("mode")
        metadata_period = metadata.get("period")
        rows = [
            (asset, code, period, stamp.strftime("%Y-%m-%d %H:%M:%S"),
             float(row["open"]), float(row["high"]), float(row["low"]),
             float(row["close"]), float(row["volume"]), source, unit, mode,
             metadata_period)
            for _, row in frame.iterrows() for stamp in [pd.Timestamp(row["datetime"])]
        ]
        with self._connection_factory() as connection:
            connection.executemany(
                """INSERT OR REPLACE INTO minute_bar
                   (asset,code,period,dt,open,high,low,close,volume,
                    volume_source,volume_unit,volume_mode,volume_period)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )

    def load_minute(self, asset: str, code: str, period: str) -> pd.DataFrame:
        frame = pd.read_sql_query(
            "SELECT dt,open,close,high,low,volume,volume_source,volume_unit,"
            "volume_mode,volume_period FROM minute_bar "
            "WHERE asset=? AND code=? AND period=? ORDER BY dt",
            self._connection_factory(), params=(asset, code, period),
        )
        if frame.empty:
            return frame
        frame = frame.rename(columns={"dt": "datetime"})
        frame["datetime"] = pd.to_datetime(frame["datetime"])
        frame["date"] = frame["datetime"].dt.normalize()
        return frame


    def load_daily_history_for_codes(
        self, asset: str, codes: list[str], after_date: str,
    ) -> pd.DataFrame:
        """Load forward daily bars for a bounded set of symbols in one query."""
        normalized = sorted({str(code) for code in codes if code not in (None, "")})
        if not normalized:
            return pd.DataFrame(columns=["code", "date", "close", "high", "low"])
        placeholders = ",".join("?" for _ in normalized)
        sql = (
            "SELECT code,date,close,high,low FROM daily_bar "
            f"WHERE asset=? AND code IN ({placeholders}) AND date>? "
            "ORDER BY code,date"
        )
        return pd.read_sql_query(
            sql, self._connection_factory(),
            params=(asset, *normalized, after_date),
        )



    def prune_minute_bars(self) -> dict:
        """Keep the latest configured number of stored trading dates per minute period."""
        result = {}
        with self._connection_factory() as connection:
            periods = [row[0] for row in connection.execute(
                "SELECT DISTINCT period FROM minute_bar"
            ).fetchall()]
            for period in periods:
                keep = MINUTE_RETAIN_DAYS.get(period)
                if keep is None:
                    continue
                row = connection.execute(
                    "SELECT substr(dt,1,10) FROM minute_bar WHERE period=? "
                    "GROUP BY substr(dt,1,10) ORDER BY 1 DESC LIMIT 1 OFFSET ?",
                    (period, keep - 1),
                ).fetchone()
                if row is None:
                    result[period] = 0
                    continue
                cursor = connection.execute(
                    "DELETE FROM minute_bar WHERE period=? AND substr(dt,1,10) < ?",
                    (period, row[0]),
                )
                result[period] = cursor.rowcount
        return result



__all__ = ["SQLiteV1MarketBarRepository", "MINUTE_RETAIN_DAYS"]
