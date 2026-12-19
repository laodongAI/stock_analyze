"""Read-only readiness diagnostics for point-in-time V1 backtest inputs.

This is a diagnostic gate, not a backtest data adapter. It never creates tables,
repairs history, or substitutes current-state values for missing historical data.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from .v1_execution_constraints import continuous_status, previous_close

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")

_REQUIRED_COLUMNS = {
    "minute_bar": {
        "asset", "code", "period", "dt", "open", "high", "low", "close", "volume",
        "volume_source", "volume_unit", "volume_mode", "volume_period",
    },
    "daily_bar": {"asset", "code", "date", "open", "high", "low", "close", "volume"},
    "bond_profile_history": {"id", "code", "observed_at", "profile_json", "fingerprint"},
    "bond_profile_event_history": {
        "id", "code", "event_type", "event_status", "announced_date", "effective_date",
        "last_trade_date", "redemption_date", "observed_at", "source", "raw_json",
    },
    "market_tick": {
        "code", "ts", "price", "amount", "premium", "stock_code", "stock_price",
        "stock_chg", "trading_status", "market_phase", "best_bid", "best_ask",
    },
}


class V1BacktestDataPreflight:
    """Inspect V1 SQLite coverage without mutating the source database."""

    def __init__(self, database_path: str = "data_cache/store.db") -> None:
        self.database_path = str(Path(database_path).expanduser().resolve())

    @staticmethod
    def _aware(value: datetime, field: str) -> datetime:
        if value.tzinfo is None:
            raise ValueError(f"{field} 必须包含时区")
        return value.astimezone(EXCHANGE_TZ)

    @staticmethod
    def _history_count_as_of(db: sqlite3.Connection, table: str, code: str,
                             as_of: datetime) -> int:
        rows = db.execute(
            f"SELECT observed_at FROM {table} WHERE code=? AND substr(observed_at,1,10)<=?",
            (str(code), as_of.date().isoformat()),
        ).fetchall()
        count = 0
        for row in rows:
            try:
                observed = datetime.fromisoformat(str(row["observed_at"]))
            except ValueError as exc:
                raise ValueError(f"{table} contains an invalid observed_at timestamp") from exc
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=EXCHANGE_TZ)
            if observed.astimezone(EXCHANGE_TZ) <= as_of:
                count += 1
        return count

    def inspect(self, *, code: str, timeframe: str, start: datetime,
                end: datetime) -> dict[str, Any]:
        start_local = self._aware(start, "start")
        end_local = self._aware(end, "end")
        if start_local >= end_local:
            raise ValueError("start 必须早于 end")
        periods = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "60m": "60"}
        if timeframe not in {*periods, "1d", "daily"}:
            raise ValueError(f"不支持的周期: {timeframe}")
        if timeframe in {"1d", "daily"}:
            blockers_for_daily = {
                "code": "DAILY_EXECUTION_CONSTRAINTS_UNAVAILABLE",
                "message": "当前日线执行 Bar 无法验证逐 Bar 停复牌、涨跌幅限制和可信成交量，不能用于可成交回测",
            }
        else:
            blockers_for_daily = None
        path = Path(self.database_path)
        blockers: list[dict[str, str]] = []
        tables: dict[str, Any] = {}
        if blockers_for_daily is not None:
            blockers.append(blockers_for_daily)
        if not path.is_file():
            return {
                "ready": False, "database": self.database_path,
                "code": str(code), "timeframe": timeframe,
                "start": start_local.isoformat(), "end": end_local.isoformat(),
                "market_source": "unavailable",
                "policy": {"read_only": True, "no_current_state_backfill": True,
                           "note": "检查行情库配置与挂载状态，恢复后重新预检。"},
                "tables": {}, "blockers": [{"code": "V1_DATABASE_MISSING", "message": "所选行情数据库不存在"}],
            }

        uri = path.as_uri() + "?mode=ro"
        with closing(connect_sqlite(uri, uri=True, timeout=10, query_only=True)) as db:
            db.execute("BEGIN")
            existing = {row["name"] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            required_tables = dict(_REQUIRED_COLUMNS)
            if timeframe in {"1d", "daily"}:
                required_tables.pop("minute_bar", None)
            for table, required in required_tables.items():
                if table not in existing:
                    tables[table] = {"exists": False, "missing_columns": sorted(required), "rows_in_window": 0}
                    blockers.append({"code": f"TABLE_MISSING:{table}", "message": f"缺少历史数据表 {table}"})
                    continue
                columns = {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")').fetchall()}
                missing = sorted(required - columns)
                row_count = 0
                if not missing:
                    if table == "minute_bar":
                        period = periods.get(timeframe)
                        if period:
                            row_count = db.execute(
                                """SELECT COUNT(*) FROM minute_bar
                                   WHERE asset='bond' AND code=? AND period=?
                                   AND datetime(dt, printf('+%s minutes', ?))>=datetime(?) AND datetime(dt, printf('+%s minutes', ?))<=datetime(?)""",
                                (str(code), period, period, start_local.strftime("%Y-%m-%d %H:%M:%S"),
                                 period, end_local.strftime("%Y-%m-%d %H:%M:%S")),
                            ).fetchone()[0]
                    elif table == "daily_bar":
                        if timeframe in periods:
                            # Intraday limit checks need the last completed daily close before the window.
                            reference = previous_close(db, code, start_local.date())
                            row_count = int(reference is not None)
                        else:
                            row_count = db.execute(
                                """SELECT COUNT(*) FROM daily_bar WHERE asset='bond' AND code=?
                                   AND datetime(date || ' 15:00:00')>=datetime(?)
                                   AND datetime(date || ' 15:00:00')<=datetime(?)""",
                                (str(code), start_local.strftime("%Y-%m-%d %H:%M:%S"),
                                 end_local.strftime("%Y-%m-%d %H:%M:%S")),
                            ).fetchone()[0]
                    elif table == "market_tick":
                        row_count = db.execute(
                            "SELECT COUNT(*) FROM market_tick WHERE code=? AND substr(ts,1,10)>=? AND substr(ts,1,10)<=?",
                            (str(code), start_local.date().isoformat(), end_local.date().isoformat()),
                        ).fetchone()[0]
                    elif table in {"bond_profile_history", "bond_profile_event_history"}:
                        # Require an observation available at the beginning of the window.
                        # A malformed timestamp is not equivalent to absent history.
                        try:
                            row_count = self._history_count_as_of(
                                db, table, str(code), start_local)
                        except ValueError:
                            blockers.append({
                                "code": f"INVALID_HISTORY_TIMESTAMP:{table}",
                                "message": f"{table} 存在无法解析的历史观测时间戳",
                            })
                            row_count = 0
                tables[table] = {
                    "exists": True, "missing_columns": missing, "rows_in_window": int(row_count),
                }
                if missing:
                    blockers.append({"code": f"COLUMNS_MISSING:{table}",
                                      "message": f"{table} 缺少字段: {', '.join(missing)}"})
                elif table == "minute_bar" and timeframe in periods and row_count == 0:
                    blockers.append({"code": f"NO_WINDOW_DATA:{table}",
                                      "message": f"{table} 在指定标的和时间范围内没有数据"})
                elif table == "daily_bar" and row_count == 0:
                    detail = ("缺少回测窗口开始前的上一交易日收盘参考价"
                              if timeframe in periods else "指定标的在回测窗口内没有日线数据")
                    blockers.append({"code": f"NO_WINDOW_DATA:{table}", "message": detail})
                elif table == "market_tick" and row_count == 0:
                    blockers.append({"code": f"NO_WINDOW_DATA:{table}",
                                      "message": "指定标的在回测窗口内没有历史市场状态快照"})
                elif table in {"bond_profile_history", "bond_profile_event_history"} and row_count == 0:
                    blockers.append({"code": f"NO_ASOF_HISTORY:{table}",
                                      "message": f"{table} 没有该标的在回测开始时点之前的历史记录"})


            if timeframe in periods:
                minute_info = tables.get("minute_bar", {})
                if minute_info.get("exists") and not minute_info.get("missing_columns"):
                    volume_rows = db.execute(
                        """SELECT volume_source,volume_unit,volume_mode,volume_period FROM minute_bar
                           WHERE asset='bond' AND code=? AND period=?
                           AND datetime(dt, printf('+%s minutes', ?))<=datetime(?)
                           ORDER BY dt DESC LIMIT 5000""",
                        (str(code), periods[timeframe], periods[timeframe],
                         end_local.strftime("%Y-%m-%d %H:%M:%S")),
                    ).fetchall()
                    volume_values = {(
                        str(row["volume_source"] or ""), str(row["volume_unit"] or ""),
                        str(row["volume_mode"] or ""), str(row["volume_period"] or ""),
                    ) for row in volume_rows}
                    trusted_sources = {"eastmoney_push2his", "akshare_eastmoney_cov_min", "sina_kline"}
                    volume_trusted = (
                        len(volume_values) == 1 and
                        next(iter(volume_values))[0] in trusted_sources and
                        next(iter(volume_values))[1:] == ("手", "per_bar", periods[timeframe])
                    )
                    tables["bond_volume_provenance"] = {
                        "exists": bool(volume_rows), "missing_columns": [],
                        "rows_in_window": len(volume_rows),
                    }
                    if not volume_trusted:
                        blockers.append({"code": "UNTRUSTED_BOND_VOLUME_PROVENANCE",
                                          "message": "债券成交量来源/单位/周期不一致或历史预热数据缺少可信元数据，不能验证成交容量"})
            # Resolve the underlying stock only from tick observations inside the
            # requested window. A missing or changing mapping blocks linkage-dependent runs.
            tick_info = tables.get("market_tick", {})
            if tick_info.get("exists") and not tick_info.get("missing_columns"):
                mapping_rows = db.execute(
                    "SELECT ts,stock_code,trading_status,market_phase FROM market_tick WHERE code=? AND substr(ts,1,10)>=? AND substr(ts,1,10)<=?",
                    (str(code), start_local.date().isoformat(), end_local.date().isoformat()),
                ).fetchall()
                mapped_codes: set[str] = set()
                mapping_observations = 0
                missing_mapping_observations = 0
                continuous_ticks = 0
                for item in mapping_rows:
                    try:
                        observed = datetime.fromisoformat(str(item["ts"]))
                    except ValueError:
                        mapping_observations += 1
                        missing_mapping_observations += 1
                        continue
                    if observed.tzinfo is None:
                        observed = observed.replace(tzinfo=EXCHANGE_TZ)
                    observed = observed.astimezone(EXCHANGE_TZ)
                    if not start_local <= observed <= end_local:
                        continue
                    mapping_observations += 1
                    continuous_ticks += continuous_status(item["trading_status"], item["market_phase"])
                    stock_code = str(item["stock_code"] or "").strip()
                    if stock_code:
                        mapped_codes.add(stock_code)
                    else:
                        missing_mapping_observations += 1
                if timeframe in periods:
                    tables["continuous_trading_ticks"] = {
                        "exists": True, "missing_columns": [], "rows_in_window": continuous_ticks,
                    }
                    if not continuous_ticks:
                        blockers.append({
                            "code": "NO_CONTINUOUS_TRADING_EVIDENCE",
                            "message": "窗口内无可验证的正常连续交易快照。核查停牌、交易状态及市场阶段，禁止用当前状态回填。",
                        })
                tables["stock_mapping"] = {
                    "exists": bool(mapped_codes), "missing_columns": [],
                    "rows_in_window": mapping_observations,
                    "unique_stock_codes": sorted(mapped_codes),
                    "missing_observations": missing_mapping_observations,
                }
                if missing_mapping_observations:
                    blockers.append({"code": "STOCK_MAPPING_INCOMPLETE",
                                      "message": "回测窗口内存在缺失正股代码的历史行情快照"})
                if len(mapped_codes) != 1:
                    reason = "未找到回测窗口内的正股映射" if not mapped_codes else "回测窗口内正股映射发生变化，需逐时点解析"
                    blockers.append({"code": "STOCK_MAPPING_UNRESOLVED", "message": reason})
                elif not missing_mapping_observations:
                    stock_code = next(iter(mapped_codes))
                    if timeframe in {"1d", "daily"}:
                        stock_rows = db.execute(
                            "SELECT COUNT(*) FROM daily_bar WHERE asset='stock' AND code=? AND datetime(date || ' 15:00:00')>=datetime(?) AND datetime(date || ' 15:00:00')<=datetime(?)",
                            (stock_code, start_local.strftime("%Y-%m-%d %H:%M:%S"), end_local.strftime("%Y-%m-%d %H:%M:%S")),
                        ).fetchone()[0]
                    else:
                        stock_rows = db.execute(
                            "SELECT COUNT(*) FROM minute_bar WHERE asset='stock' AND code=? AND period=? AND datetime(dt, printf('+%s minutes', ?))>=datetime(?) AND datetime(dt, printf('+%s minutes', ?))<=datetime(?)",
                            (stock_code, periods[timeframe], periods[timeframe], start_local.strftime("%Y-%m-%d %H:%M:%S"),
                             periods[timeframe], end_local.strftime("%Y-%m-%d %H:%M:%S")),
                        ).fetchone()[0]
                    tables["stock_bars"] = {
                        "exists": True, "missing_columns": [], "rows_in_window": int(stock_rows),
                    }
                    if stock_rows == 0:
                        blockers.append({"code": "NO_STOCK_BAR_COVERAGE",
                                          "message": "映射正股在指定周期和时间范围内没有历史 K 线"})

        return {
            "ready": not blockers, "database": self.database_path,
            "market_source": "v2_replica" if "market_snapshot_v2" in existing else "collector",
            "code": str(code), "timeframe": timeframe,
            "start": start_local.isoformat(), "end": end_local.isoformat(),
            "tables": tables, "blockers": blockers,
            "policy": {
                "read_only": True,
                "no_current_state_backfill": True,
                "note": "此检查只验证表结构和粗粒度覆盖；不能替代逐 Bar 时间点完整性、复权口径、正股映射及成交约束验证。",
            },
        }
