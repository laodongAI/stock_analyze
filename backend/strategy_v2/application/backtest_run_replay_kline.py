"""Application use case for provenance-verified backtest K-line replay."""
from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any


class ReplayKlineError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class BacktestRunReplayKlineService:
    def __init__(self, *, run_repository: Any, report_repository: Any,
                 replay_indicators: Any) -> None:
        self._runs = run_repository
        self._reports = report_repository
        self._indicators = replay_indicators

    def query(self, run_id: str, code: str, start_at: datetime,
              end_at: datetime) -> dict[str, Any]:
        try:
                run = self._runs.get_run(run_id)
                if run.get("status") not in {"completed", "blocked"} or not run.get("report_id"):
                    raise ReplayKlineError(409, "回测运行尚未完成或没有正式报告，不能回放")
                report = self._reports.get_report(run["report_id"])
                if (
                    report is None or report.get("run_id") != run_id
                    or report.get("snapshot_id") != run.get("snapshot_id")
                ):
                    raise ReplayKlineError(409, "回测报告与运行实例/快照绑定不一致")
                evidence = self._runs.list_decision_evidence(run_id)
                manifest = report.get("market_bar_manifest")
                if not isinstance(manifest, Mapping) or manifest.get("complete") is not True:
                    raise ReplayKlineError(409, "该运行没有完整、可验证的运行内行情 Bar manifest")
                if (
                    manifest.get("expected_bar_count") != len(evidence)
                    or manifest.get("bar_count") != len(evidence)
                ):
                    raise ReplayKlineError(409, "行情 Bar manifest 与逐 Bar 证据数量不一致")
                timeframe = str((report.get("trade_reconstruction") or {}).get("timeframe") or "")
                bars: list[dict[str, Any]] = []
                for record in evidence:
                    if record.get("symbol") != code or record.get("timeframe") != timeframe:
                        continue
                    payload = record.get("payload")
                    if (
                        not isinstance(payload, Mapping)
                        or record.get("run_id") != run_id
                        or record.get("snapshot_id") != run.get("snapshot_id")
                        or payload.get("run_id") != run_id
                        or payload.get("snapshot_id") != run.get("snapshot_id")
                        or payload.get("symbol") != code
                        or payload.get("timeframe") != timeframe
                        or payload.get("closed_bar") is not True
                        or payload.get("as_of") != record.get("bar_timestamp")
                        or payload.get("bar_timestamp") != record.get("bar_timestamp")
                    ):
                        raise ReplayKlineError(409, "运行内逐 Bar 证据的 run/snapshot/标的/时间身份不一致")
                    market = payload.get("market_bar")
                    if (
                        not isinstance(market, Mapping)
                        or market.get("complete") is not True
                        or market.get("timestamp") != record.get("bar_timestamp")
                        or market.get("timeframe") != timeframe
                    ):
                        raise ReplayKlineError(409, "该运行的标的行情 Bar 存在缺失、未收盘或时间身份不一致")
                    stamp = datetime.fromisoformat(str(market.get("timestamp") or "").replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        raise ReplayKlineError(409, "运行内行情 Bar 时间戳缺少时区")
                    # Normalize to UTC before sorting, de-duplicating, comparing windows,
                    # and joining MFE/MAE markers. ISO strings with different offsets are
                    # not chronologically sortable as plain strings.
                    stamp = stamp.astimezone(timezone.utc)
                    ohlcv = market.get("ohlcv")
                    if not isinstance(ohlcv, Mapping):
                        raise ReplayKlineError(409, "运行内行情 Bar 缺少 OHLCV")
                    values = [ohlcv.get(key) for key in ("open", "high", "low", "close", "volume")]
                    if any(not isinstance(value, (int, float)) or isinstance(value, bool)
                           or not math.isfinite(float(value)) for value in values):
                        raise ReplayKlineError(409, "运行内行情 Bar 含有无效 OHLCV 数值")
                    open_price, high_price, low_price, close_price, volume = map(float, values)
                    if (
                        min(open_price, high_price, low_price, close_price) <= 0
                        or volume < 0
                        or high_price < max(open_price, close_price, low_price)
                        or low_price > min(open_price, close_price, high_price)
                    ):
                        raise ReplayKlineError(409, "运行内行情 Bar 的 OHLC 关系或成交量不合法")
                    bars.append({
                        "timestamp": stamp.isoformat(),
                        "open": open_price, "high": high_price,
                        "low": low_price, "close": close_price, "volume": volume,
                    })
                bars.sort(key=lambda item: datetime.fromisoformat(item["timestamp"]))
                bar_instants = [datetime.fromisoformat(item["timestamp"]) for item in bars]
                if len(set(bar_instants)) != len(bar_instants):
                    raise ReplayKlineError(409, "运行内行情 Bar 存在重复时间点")
                start_utc = start_at.astimezone(timezone.utc)
                end_utc = end_at.astimezone(timezone.utc)
                window_bars = [
                    item for item in bars
                    if start_utc <= datetime.fromisoformat(item["timestamp"]) <= end_utc
                ]
                if not window_bars:
                    raise ReplayKlineError(404, "该回测运行没有此标的在指定区间内的持久化行情 Bar；不会回退到实时行情")
                warmup_bars = [
                    item for item in bars
                    if datetime.fromisoformat(item["timestamp"]) < start_utc
                ][-26:]
                bars = warmup_bars + window_bars
                if len(bars) > 2000:
                    raise ReplayKlineError(422, "回放区间超过2000根 Bar，请缩小时间范围")
                reconstruction = report.get("trade_reconstruction") or {}
                trades = []
                marks = []
                bars_by_stamp = {item["timestamp"]: item for item in bars}
                for trade in reconstruction.get("closed_trade_lots", []):
                    if not isinstance(trade, Mapping) or str(trade.get("code") or "") != code:
                        continue
                    entry_at, exit_at = str(trade.get("entry_at") or ""), str(trade.get("exit_at") or "")
                    if not entry_at or not exit_at:
                        continue
                    entry_stamp = datetime.fromisoformat(entry_at.replace("Z", "+00:00"))
                    exit_stamp = datetime.fromisoformat(exit_at.replace("Z", "+00:00"))
                    if entry_stamp.tzinfo is None or exit_stamp.tzinfo is None:
                        raise ReplayKlineError(409, "FIFO 交易回合时间戳缺少时区")
                    entry_stamp = entry_stamp.astimezone(timezone.utc)
                    exit_stamp = exit_stamp.astimezone(timezone.utc)
                    if entry_stamp > end_utc or exit_stamp < start_utc:
                        continue
                    entry_price = float(trade.get("entry_price") or 0)
                    exit_price = float(trade.get("exit_price") or 0)
                    trade_ret = float(trade.get("ret") or 0)
                    if any(not math.isfinite(value) for value in (entry_price, exit_price, trade_ret)) or min(entry_price, exit_price) <= 0:
                        raise ReplayKlineError(409, "FIFO 交易回合包含无效价格或收益率")
                    trades.append({
                        "entry_time": entry_stamp.isoformat(), "exit_time": exit_stamp.isoformat(),
                        "entry_price": entry_price, "exit_price": exit_price, "ret": trade_ret,
                    })
                    for field, kind, key in (
                        ("mfe_at", "mfe_peak", "high"), ("mae_at", "mae_trough", "low"),
                    ):
                        stamp = str(trade.get(field) or "")
                        bar = bars_by_stamp.get(stamp)
                        if bar is None:
                            # ISO offsets may differ while denoting the same instant.
                            try:
                                target = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                                bar = next((item for item in bars if datetime.fromisoformat(
                                    item["timestamp"].replace("Z", "+00:00")) == target), None)
                            except ValueError:
                                bar = None
                        if bar is not None:
                            marks.append({
                                "time": bar["timestamp"], "price": bar[key], "kind": kind,
                                "text": f"{'MFE' if kind == 'mfe_peak' else 'MAE'} {float(trade.get('max_favorable_excursion_pct' if kind == 'mfe_peak' else 'max_adverse_excursion_pct') or 0) * 100:.2f}%",
                            })
                opens = [item["open"] for item in bars]
                highs = [item["high"] for item in bars]
                lows = [item["low"] for item in bars]
                closes = [item["close"] for item in bars]
                return {
                    "ok": True, "run_id": run_id, "code": code,
                    "day": start_at.date().isoformat(), "timeframe": timeframe,
                    "fill_count": sum(1 for item in report.get("fills", []) if isinstance(item, Mapping) and str(item.get("symbol") or "") == code),
                    "times": [item["timestamp"] for item in bars],
                    "ohlc": [[item["open"], item["close"], item["low"], item["high"]] for item in bars],
                    "volume": [item["volume"] for item in bars],
                    "indicators": self._indicators(highs, lows, closes),
                    "trades": trades, "marks": marks,
                    "provenance": {
                        "source": "v2_persisted_run_decision_evidence",
                        "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
                        "evidence_count": len(evidence), "returned_bar_count": len(bars), "warmup_bar_count": len(warmup_bars),
                        "market_bar_manifest_hash": manifest.get("sha256") or manifest.get("manifest_hash"),
                    },
                }
            except ReplayKlineError:
                raise
            except BacktestRunError as exc:
                raise ReplayKlineError(404, str(exc)) from exc
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ReplayKlineError(409, "运行内行情/成交证据无法构成安全回放") from exc
        


__all__ = ["BacktestRunReplayKlineService", "ReplayKlineError"]
