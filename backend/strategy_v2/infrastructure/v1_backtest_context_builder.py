"""Build reproducible, point-in-time V1 backtest inputs from read-only SQLite data.

This is deliberately a market-data builder, not an API or an execution engine. It
refuses ambiguous stock mappings and incomplete feature provenance. Account-dependent
risk is calculated later by the runner from its sequential paper ledger; it is never
fabricated or backfilled from current account state.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

from dataclasses import dataclass
from datetime import datetime, timedelta
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import json
import math
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.execution_model import ExecutionBar
from backend.strategy_v2.application.native_market_feature_provider import NativeMarketFeatureProvider
from backend.strategy_v2.application.native_evaluator_feature_builder import build_strategy_suite_feature_view
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter
from backend.strategy_v2.infrastructure.v1_strategy_feature_provider import V1StrategyFeatureProvider

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
RiskStateResolver = Callable[[str, datetime, Mapping[str, object]], Mapping[str, float]]


@dataclass(frozen=True, slots=True)
class BuiltBacktestInputs:
    contexts: tuple[DecisionContext, ...]
    future_bars_by_timestamp: Mapping[datetime, tuple[ExecutionBar, ...]]
    provenance: Mapping[str, object]
    future_bars_by_symbol_timestamp: Mapping[tuple[str, datetime], tuple[ExecutionBar, ...]] | None = None


class V1ContextMarketDataError(RuntimeError):
    """Historical market inputs are absent, stale, or unusable for this window."""


class V1ContextContractError(RuntimeError):
    """Point-in-time timestamps, mappings, or context invariants are inconsistent."""


class V1ContextRiskStateError(RuntimeError):
    """An optional historical risk-state resolver failed or returned unusable data."""


class V1BacktestContextBuilder:
    """Construct one context per completed bond bar using only information available then."""

    def __init__(
        self,
        database_path: str = "data_cache/store.db",
        *,
        risk_state_resolver: RiskStateResolver | None = None,
        history_limit: int = 5000,
        index_code: str | None = None,
    ) -> None:
        self.database_path = str(Path(database_path).expanduser().resolve())
        configured_index = index_code if index_code is not None else os.getenv(
            "STRATEGY_V2_MARKET_INDEX_CODE", "399006"
        )
        self.index_code = str(configured_index).strip() if configured_index else None
        if configured_index is not None and not self.index_code:
            raise ValueError("index_code 不能为空字符串")
        self.market = V1SQLiteMarketDataAdapter(self.database_path)
        self.features = V1StrategyFeatureProvider(self.database_path)
        self.risk_state_resolver = risk_state_resolver
        self.history_limit = max(100, min(int(history_limit), 20000))
        self.native_features = NativeMarketFeatureProvider(
            self.market, history_limit=self.history_limit,
        )

    @staticmethod
    def _local(value: datetime, field: str) -> datetime:
        if value.tzinfo is None:
            raise V1ContextContractError(f"{field} must be timezone-aware")
        return value.astimezone(EXCHANGE_TZ)

    def _stock_code_as_of(self, bond_code: str, as_of: datetime) -> tuple[str, str]:
        """Resolve the latest historically observed bond->stock mapping.

        Tick snapshots are preferred. If that table/observation is absent, the
        append-only bond profile history is a valid as-of source; the mutable
        current universe/profile tables are deliberately never consulted.
        """
        path = Path(self.database_path)
        if not path.is_file():
            raise FileNotFoundError(self.database_path)
        with closing(connect_sqlite(path.as_uri() + "?mode=ro", uri=True, timeout=10, query_only=True)) as db:
            tick_rows = []
            try:
                tick_rows = db.execute(
                    """SELECT ts, stock_code FROM market_tick
                       WHERE code=? AND substr(ts,1,10)<=?
                       ORDER BY ts DESC LIMIT 10000""",
                    (str(bond_code), as_of.date().isoformat()),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                # Only a genuinely absent legacy table is an optional source.
                # Lock, I/O, corruption and other database errors must remain
                # visible to the service's database-failure classifier.
                if "no such table" not in str(exc).lower():
                    raise
                tick_rows = []

            observed: list[tuple[datetime, str]] = []
            for row in tick_rows:
                try:
                    stamp = datetime.fromisoformat(str(row["ts"]))
                except (TypeError, ValueError) as exc:
                    raise V1ContextMarketDataError(
                        f"{bond_code} 历史行情正股映射包含无效时间戳"
                    ) from exc
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=EXCHANGE_TZ)
                stamp = stamp.astimezone(EXCHANGE_TZ)
                if stamp <= as_of:
                    observed.append((stamp, str(row["stock_code"] or "").strip()))
            if observed:
                latest_stamp = max(item[0] for item in observed)
                latest_codes = {code for stamp, code in observed if stamp == latest_stamp and code}
                if len(latest_codes) == 1:
                    return next(iter(latest_codes)), "market_tick"
                if len(latest_codes) > 1:
                    raise V1ContextContractError(
                        f"{bond_code} 在 {latest_stamp.isoformat()} 的行情正股映射冲突"
                    )
                raise V1ContextMarketDataError(
                    f"{bond_code} 在 {latest_stamp.isoformat()} 的最新行情正股映射为空"
                )

            # Profile history records the stock_code observed by the profile
            # sync job and is also point-in-time. Never fall back to bond_profile
            # or universe, which contain mutable latest values only.
            try:
                profile_rows = db.execute(
                    """SELECT observed_at, profile_json FROM bond_profile_history
                       WHERE code=? AND substr(observed_at,1,10)<=?
                       ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                    (str(bond_code), as_of.date().isoformat()),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower():
                    raise
                profile_rows = []
        profile_observed: list[tuple[datetime, str]] = []
        for row in profile_rows:
            try:
                stamp = datetime.fromisoformat(str(row["observed_at"]))
                profile = json.loads(row["profile_json"])
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                raise V1ContextMarketDataError(
                    f"{bond_code} 历史债券档案包含无效时间戳或 JSON"
                ) from exc
            if not isinstance(profile, Mapping):
                raise V1ContextMarketDataError(
                    f"{bond_code} 历史债券档案结构不是对象"
                )
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=EXCHANGE_TZ)
            stamp = stamp.astimezone(EXCHANGE_TZ)
            if stamp <= as_of:
                profile_observed.append((stamp, str(profile.get("stock_code") or "").strip()))
        if profile_observed:
            latest_stamp = max(item[0] for item in profile_observed)
            latest_codes = {code for stamp, code in profile_observed if stamp == latest_stamp and code}
            if len(latest_codes) == 1:
                return next(iter(latest_codes)), "bond_profile_history"
            if len(latest_codes) > 1:
                raise V1ContextContractError(
                    f"{bond_code} 在 {latest_stamp.isoformat()} 的历史档案正股映射冲突"
                )
            raise V1ContextMarketDataError(
                f"{bond_code} 在 {latest_stamp.isoformat()} 的最新历史档案正股映射为空"
            )
        raise V1ContextMarketDataError(
            f"{bond_code} 在 {as_of.isoformat()} 之前没有可用的历史正股映射"
        )

    def build_many(
        self,
        *,
        bond_codes: Sequence[str],
        timeframe: str,
        start: datetime,
        end: datetime,
        run_id: str,
        snapshot_id: str,
        index_code: str | None = None,
        strategy_expressions: Mapping[str, Mapping] | None = None,
    ) -> BuiltBacktestInputs:
        """Build deterministic PIT inputs for a bounded fixed set of bonds.

        This only assembles per-symbol market inputs. It does not make the
        portfolio runner multi-symbol capable; the runner must consume the
        per-symbol next-bar index and batch equal timestamps before enabling it.
        """
        if isinstance(bond_codes, (str, bytes)):
            raise V1ContextContractError("bond_codes 必须是代码数组，不能是字符串")
        normalized = [str(code).strip() for code in bond_codes]
        if not normalized or len(normalized) > 10:
            raise V1ContextContractError("固定标的池必须包含1至10只可转债")
        if any(len(code) != 6 or not code.isdigit() for code in normalized):
            raise V1ContextContractError("标的池包含无效可转债代码")
        if len(set(normalized)) != len(normalized):
            raise V1ContextContractError("标的池不能包含重复可转债代码")

        per_symbol: dict[str, BuiltBacktestInputs] = {}
        for code in sorted(normalized):
            built = self.build(
                bond_code=code, timeframe=timeframe, start=start, end=end,
                run_id=run_id, snapshot_id=snapshot_id, index_code=index_code,
                strategy_expressions=strategy_expressions,
            )
            if any(context.symbol != code for context in built.contexts):
                raise V1ContextContractError(f"{code} 的 PIT builder 返回了其他标的上下文")
            per_symbol[code] = built

        contexts = tuple(sorted(
            (context for built in per_symbol.values() for context in built.contexts),
            key=lambda context: (context.bar_timestamp, context.symbol),
        ))
        identities = [(context.symbol, context.timeframe, context.bar_timestamp) for context in contexts]
        if len(identities) != len(set(identities)):
            raise V1ContextContractError("多标的上下文包含重复 symbol/timeframe/Bar 时间戳")

        by_symbol_time: dict[tuple[str, datetime], tuple[ExecutionBar, ...]] = {}
        by_time: dict[datetime, list[ExecutionBar]] = {}
        for code, built in per_symbol.items():
            for stamp, bars in built.future_bars_by_timestamp.items():
                key = (code, stamp)
                if key in by_symbol_time:
                    raise V1ContextContractError(f"{code} 在 {stamp.isoformat()} 的下一 Bar 索引重复")
                ordered_bars = tuple(sorted(bars, key=lambda bar: bar.timestamp))
                if any(ordered_bars[i].timestamp >= ordered_bars[i + 1].timestamp
                       for i in range(len(ordered_bars) - 1)):
                    raise V1ContextContractError(f"{code} 在 {stamp.isoformat()} 的 future Bars 顺序无效")
                by_symbol_time[key] = ordered_bars
                by_time.setdefault(stamp, []).extend(ordered_bars)

        symbols = {code: dict(built.provenance) for code, built in per_symbol.items()}
        provenance = {
            "source": "v1_sqlite_read_only",
            "timeframe": timeframe,
            "start": min((item.get("start", "") for item in symbols.values()), default=""),
            "end": max((item.get("end", "") for item in symbols.values()), default=""),
            "symbol_count": len(per_symbol),
            "symbols": symbols,
            "bar_count": len(contexts),
            "read_only": all(item.get("read_only") is True for item in symbols.values()),
            "no_current_state_backfill": all(item.get("no_current_state_backfill") is True for item in symbols.values()),
            "point_in_time": all(item.get("point_in_time") is True for item in symbols.values()),
            "risk_state_source": "sequential_portfolio_ledger_at_runner",
            "risk_state_deferred_to_runner": True,
        }
        return BuiltBacktestInputs(
            contexts=contexts,
            future_bars_by_timestamp={stamp: tuple(sorted(bars, key=lambda bar: bar.timestamp))
                                      for stamp, bars in by_time.items()},
            provenance=provenance,
            future_bars_by_symbol_timestamp=by_symbol_time,
        )

    def build(
        self,
        *,
        bond_code: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        run_id: str,
        snapshot_id: str,
        index_code: str | None = None,
        strategy_expressions: Mapping[str, Mapping] | None = None,
    ) -> BuiltBacktestInputs:
        selected_index_code = self.index_code if index_code is None else str(index_code).strip()
        if index_code is not None and not selected_index_code:
            raise V1ContextContractError("index_code 不能为空字符串")
        start_local = self._local(start, "start")
        end_local = self._local(end, "end")
        if start_local >= end_local:
            raise V1ContextContractError("start must be earlier than end")
        if not bond_code.strip() or not run_id.strip() or not snapshot_id.strip():
            raise V1ContextContractError("bond_code, run_id and snapshot_id are required")
        # Include later bars only as execution candidates; contexts remain inside [start, end].
        execution_end = end_local + timedelta(days=1)
        try:
            loaded = self.market.load(
                asset="bond", code=bond_code, timeframe=timeframe,
                as_of=execution_end, start=start_local, limit=self.history_limit,
            )
        except (sqlite3.Error, OSError):
            raise
        except (TypeError, ValueError) as exc:
            raise V1ContextMarketDataError("无法读取有效的债券历史 Bar") from exc
        window_bars = tuple(
            bar for bar in loaded.bars if start_local <= bar.timestamp <= end_local
        )
        if not window_bars:
            raise V1ContextMarketDataError("指定时间窗口没有已完成的债券 Bar")
        try:
            execution_bars = self.market.execution_bars(
                asset="bond", code=bond_code, timeframe=timeframe,
                as_of=execution_end, start=start_local, limit=self.history_limit,
            )
        except (sqlite3.Error, OSError):
            raise
        except (TypeError, ValueError) as exc:
            raise V1ContextMarketDataError("无法读取有效的可执行债券 Bar") from exc
        by_timestamp = {bar.timestamp: bar for bar in execution_bars}
        if len(by_timestamp) != len(execution_bars):
            raise V1ContextContractError("执行 Bar 存在重复时间戳")
        contexts: list[DecisionContext] = []
        future: dict[datetime, tuple[ExecutionBar, ...]] = {}
        stock_codes: set[str] = set()
        mapping_sources: set[str] = set()
        feature_revisions: set[str] = set()
        index_revisions: set[str] = set()
        index_timestamps: set[str] = set()

        for bar in window_bars:
            stock_code, mapping_source = self._stock_code_as_of(bond_code, bar.timestamp)
            stock_codes.add(stock_code)
            mapping_sources.add(mapping_source)
            try:
                features = self.features.build(
                    bond_code=bond_code, stock_code=stock_code, timeframe=timeframe,
                    as_of=bar.timestamp, history_limit=self.history_limit,
                    index_code=selected_index_code,
                )
            except (sqlite3.Error, OSError):
                raise
            except (TypeError, ValueError, KeyError) as exc:
                raise V1ContextMarketDataError(
                    f"{bar.timestamp.isoformat()} 的历史特征数据不可用"
                ) from exc
            meta = features.get("__meta__", {})
            if meta.get("bar_timestamp") != bar.timestamp.isoformat():
                raise V1ContextContractError(
                    f"特征 Bar 与行情 Bar 不一致: {bar.timestamp.isoformat()} != "
                    f"{meta.get('bar_timestamp')}"
                )
            if meta.get("as_of") != bar.timestamp.isoformat():
                raise V1ContextContractError("特征 as_of 与当前 Bar 时间不一致")
            if meta.get("fresh") is not True or meta.get("validity") != "valid":
                raise V1ContextMarketDataError(f"{bar.timestamp.isoformat()} 特征质量未通过")
            if strategy_expressions is not None:
                if timeframe != "5m":
                    raise V1ContextContractError(
                        "多周期反转策略必须以 5m 已完成 Bar 作为主决策周期"
                    )
                try:
                    mtf_features = build_strategy_suite_feature_view(
                        self.native_features,
                        symbols={"bond": str(bond_code)},
                        expressions=strategy_expressions,
                        as_of=bar.timestamp,
                    )
                except (TypeError, ValueError, KeyError) as exc:
                    raise V1ContextMarketDataError(
                        f"{bar.timestamp.isoformat()} 多周期策略特征不可用: {type(exc).__name__}"
                    ) from exc
                mtf_meta = mtf_features.get("__meta__", {})
                if not isinstance(mtf_meta, Mapping):
                    raise V1ContextContractError("多周期特征缺少元数据")
                try:
                    mtf_bar_timestamp = datetime.fromisoformat(
                        str(mtf_meta.get("bar_timestamp", "")).replace("Z", "+00:00")
                    )
                    mtf_as_of = datetime.fromisoformat(
                        str(mtf_meta.get("as_of", "")).replace("Z", "+00:00")
                    )
                except ValueError as exc:
                    raise V1ContextContractError("多周期特征时间戳无效") from exc
                if mtf_bar_timestamp != bar.timestamp or mtf_as_of != bar.timestamp:
                    raise V1ContextContractError(
                        "多周期特征的主 5m Bar/as_of 与历史回测决策 Bar 不一致"
                    )
                merged_features = dict(features)
                merged_meta = dict(meta)
                for feature_key, feature_value in mtf_features.items():
                    if feature_key != "__meta__":
                        merged_features[feature_key] = feature_value
                for quality_key in (
                    "feature_validity", "feature_fresh",
                    "feature_warmup_complete", "feature_provenance",
                ):
                    legacy_values = merged_meta.get(quality_key, {})
                    mtf_values = mtf_meta.get(quality_key, {})
                    merged_meta[quality_key] = {
                        **(dict(legacy_values) if isinstance(legacy_values, Mapping) else {}),
                        **(dict(mtf_values) if isinstance(mtf_values, Mapping) else {}),
                    }
                core_keys = (
                    "macd_hist_5m", "macd_dif_5m", "macd_dea_5m",
                    "macd_hist_15m", "macd_dif_15m", "macd_dea_15m",
                )
                merged_meta.update({
                    "source": "v1_sqlite_plus_native_mtf",
                    "source_revision": str(mtf_meta.get("source_revision") or meta.get("source_revision")),
                    "price_basis": str(meta.get("price_basis") or mtf_meta.get("price_basis")),
                    "timeframe": "5m",
                    "bar_timestamp": str(mtf_meta["bar_timestamp"]),
                    "as_of": str(mtf_meta["as_of"]),
                    "closed_bar": mtf_meta.get("closed_bar") is True,
                    "fresh": all(merged_meta["feature_fresh"].get(key) is True for key in core_keys),
                    "validity": (
                        "valid" if all(merged_meta["feature_validity"].values()) else "partial"
                    ),
                    "warmup_complete": all(
                        merged_meta["feature_warmup_complete"].get(key) is True for key in core_keys
                    ),
                    "native_feature_timeframes": mtf_meta.get("timeframes", {}),
                    "native_feature_assembly": "strategy_expression_feature_specs",
                })
                merged_features["__meta__"] = merged_meta
                features = merged_features
                meta = merged_meta
            # Account-dependent risk is intentionally deferred to BacktestRunner,
            # which derives it from the sequential paper ledger and as-of market marks.
            # An optional resolver may add independently sourced historical controls,
            # but it cannot replace the ledger-derived position and loss measurements.
            try:
                risk_state = (
                    self.risk_state_resolver(bond_code, bar.timestamp, features)
                    if self.risk_state_resolver is not None else {}
                )
            except (sqlite3.Error, OSError):
                raise
            except Exception as exc:
                raise V1ContextRiskStateError(
                    f"{bar.timestamp.isoformat()} 历史风险状态解析失败"
                ) from exc
            if not isinstance(risk_state, Mapping):
                raise V1ContextRiskStateError(
                    f"{bar.timestamp.isoformat()} 风险状态解析结果必须是对象"
                )
            normalized_risk_state: dict[str, float] = {}
            for key, value in risk_state.items():
                if not isinstance(key, str) or not key.strip():
                    raise V1ContextRiskStateError(
                        f"{bar.timestamp.isoformat()} 风险状态字段名必须是非空字符串"
                    )
                if (
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                ):
                    raise V1ContextRiskStateError(
                        f"{bar.timestamp.isoformat()} 风险状态字段 {key} 必须是数值"
                    )
                numeric_value = float(value)
                if not math.isfinite(numeric_value):
                    raise V1ContextRiskStateError(
                        f"{bar.timestamp.isoformat()} 风险状态字段 {key} 必须是有限数值"
                    )
                normalized_risk_state[key] = numeric_value
            contexts.append(DecisionContext(
                run_id=run_id, snapshot_id=snapshot_id, symbol=str(bond_code),
                timeframe=timeframe, as_of=bar.timestamp, bar_timestamp=bar.timestamp,
                closed_bar=True, features=features, risk_state=normalized_risk_state,
                execution_mode="backtest",
            ))
            feature_revisions.add(str(meta["source_revision"]))
            asset_revisions = meta.get("asset_source_revisions", {})
            if isinstance(asset_revisions, Mapping) and asset_revisions.get("index"):
                index_revisions.add(str(asset_revisions["index"]))
            index_stamp = meta.get("index_bar_timestamp")
            if isinstance(index_stamp, str) and index_stamp:
                index_timestamps.add(index_stamp)
            future[bar.timestamp] = tuple(
                candidate for stamp, candidate in sorted(by_timestamp.items())
                if bar.timestamp < stamp <= end_local
            )

        if len(stock_codes) != 1:
            raise V1ContextContractError(
                "回测窗口内正股映射发生变化；当前构建器不支持映射切换，必须拆分窗口"
            )
        if not all(context.features.get("__meta__", {}).get("closed_bar") is True
                   for context in contexts):
            raise V1ContextContractError("存在未证明已收盘的特征 Bar")
        provenance = {
            "source": "v1_sqlite_read_only",
            "database": "configured market database",
            "bond_code": str(bond_code),
            "stock_code": next(iter(stock_codes)),
            "index_code": selected_index_code,
            "index_source_revision_count": len(index_revisions),
            "index_source_revisions": sorted(index_revisions),
            "index_bar_timestamps": sorted(index_timestamps),
            "stock_mapping_source": (next(iter(mapping_sources)) if len(mapping_sources) == 1 else ",".join(sorted(mapping_sources))),
            "timeframe": timeframe,
            "start": start_local.isoformat(),
            "end": end_local.isoformat(),
            "bar_count": len(contexts),
            "bond_bar_revision": loaded.source_revision,
            "feature_revision_count": len(feature_revisions),
            "read_only": True,
            "no_current_state_backfill": True,
            "risk_state_source": "sequential_paper_ledger_at_runner",
            "risk_state_deferred_to_runner": True,
            "point_in_time": True,
        }
        return BuiltBacktestInputs(
            tuple(contexts), future, provenance,
            {(str(bond_code), stamp): bars for stamp, bars in future.items()},
        )
