from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3
import json

import pytest

from backend.strategy_v2.application.execution_model import ExecutionBar
from backend.strategy_v2.infrastructure.v1_backtest_context_builder import (
    BuiltBacktestInputs, V1BacktestContextBuilder, V1ContextContractError,
    V1ContextMarketDataError, V1ContextRiskStateError,
)
from backend.strategy_v2.infrastructure.v1_market_data_adapter import LoadedMarketBars
from backend.strategy_v2.indicators import Bar


TZ = __import__("zoneinfo").ZoneInfo("Asia/Shanghai")


class FakeMarket:
    def __init__(self, bars):
        self.bars = tuple(bars)

    def load(self, **kwargs):
        return LoadedMarketBars(
            "bond", "123001", kwargs["timeframe"], self.bars,
            "bars-revision", {"source": "eastmoney_push2his", "unit": "手",
                              "mode": "per_bar", "period": "5"},
        )

    def execution_bars(self, **kwargs):
        return tuple(
            ExecutionBar(
                bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume,
                True, False, 120, 80, True, True, True,
                volume_unit="手", volume_multiplier=10,
                bar_open_timestamp=bar.timestamp - timedelta(minutes=5),
            )
            for bar in self.bars
        )


class FakeFeatures:
    def build(self, *, bond_code, stock_code, timeframe, as_of, history_limit,
              index_code=None, sector_code=None):
        return {
            "bond_price": 100.0,
            "__meta__": {
                "as_of": as_of.isoformat(), "bar_timestamp": as_of.isoformat(),
                "timeframe": timeframe, "closed_bar": True, "fresh": True,
                "validity": "valid", "warmup_complete": True,
                "source": "test", "source_revision": "feature-revision",
                "price_basis": "raw", "feature_validity": {},
                "asset_source_revisions": {"bond": "bond-rev", "index": "index-rev"},
                "index_bar_timestamp": as_of.isoformat() if index_code else None,
            },
        }


def _db(path, timestamps):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE market_tick(ts TEXT, code TEXT, stock_code TEXT)")
        for stamp in timestamps:
            db.execute(
                "INSERT INTO market_tick VALUES(?,?,?)",
                (stamp.isoformat(), "123001", "000001"),
            )


def test_builder_defers_account_risk_to_sequential_runner(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    end = start + timedelta(minutes=5)
    path = tmp_path / "store.db"
    _db(path, [start])
    builder = V1BacktestContextBuilder(str(path))
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    built = builder.build(
        bond_code="123001", timeframe="5m", start=start, end=end,
        run_id="run-1", snapshot_id="snap-1",
    )
    assert built.contexts[0].risk_state == {}
    assert built.provenance["risk_state_source"] == "sequential_paper_ledger_at_runner"
    assert built.provenance["risk_state_deferred_to_runner"] is True


def test_builder_creates_asof_context_and_provenance(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    end = start + timedelta(minutes=5)
    path = tmp_path / "store.db"
    _db(path, [start])
    bars = [
        Bar(start, 100, 101, 99, 100, 1000, True),
        Bar(end, 100, 102, 99, 101, 1200, True),
    ]
    builder = V1BacktestContextBuilder(
        str(path), index_code="399001",
        risk_state_resolver=lambda code, stamp, features: {
            "estimated_loss_pct": 1.0, "single_bond_position_pct": 0.0,
            "total_position_pct": 0.0, "portfolio_drawdown_pct": 0.0,
        },
    )
    builder.market = FakeMarket(bars)
    builder.features = FakeFeatures()
    built = builder.build(
        bond_code="123001", timeframe="5m", start=start, end=end,
        run_id="run-1", snapshot_id="snap-1",
    )
    assert len(built.contexts) == 2
    assert built.contexts[0].as_of == start
    assert built.contexts[0].bar_timestamp == start
    assert built.contexts[0].features["__meta__"]["as_of"] == start.isoformat()
    assert len(built.future_bars_by_timestamp[start]) == 1
    assert built.provenance["stock_code"] == "000001"
    assert built.provenance["read_only"] is True
    assert built.provenance["point_in_time"] is True
    assert built.provenance["index_code"] == "399001"
    assert built.provenance["index_source_revision_count"] == 1
    assert built.provenance["index_source_revisions"] == ["index-rev"]
    assert built.provenance["index_bar_timestamps"] == [
        start.isoformat(), end.isoformat(),
    ]
    assert built.contexts[0].execution_mode == "backtest"


def test_builder_rejects_missing_historical_stock_mapping(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    _db(path, [])
    builder = V1BacktestContextBuilder(
        str(path),
        risk_state_resolver=lambda *args: {"estimated_loss_pct": 1.0},
    )
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    with pytest.raises(V1ContextMarketDataError, match="没有可用的历史正股映射"):
        builder.build(bond_code="123001", timeframe="5m", start=start,
                      end=start + timedelta(minutes=5), run_id="run-1",
                      snapshot_id="snap-1")


def test_builder_uses_point_in_time_profile_history_when_market_tick_is_absent(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE bond_profile_history(
                id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, profile_json TEXT
            )"""
        )
        db.execute(
            "INSERT INTO bond_profile_history(code,observed_at,profile_json) VALUES(?,?,?)",
            ("123001", (start - timedelta(days=1)).isoformat(),
             json.dumps({"code": "123001", "stock_code": "000001"})),
        )
    builder = V1BacktestContextBuilder(
        str(path),
        risk_state_resolver=lambda *args: {
            "estimated_loss_pct": 1.0, "single_bond_position_pct": 0.0,
            "total_position_pct": 0.0, "portfolio_drawdown_pct": 0.0,
        },
    )
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    built = builder.build(
        bond_code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=5), run_id="run-profile", snapshot_id="snap-profile",
    )
    assert built.provenance["stock_code"] == "000001"
    assert built.provenance["stock_mapping_source"] == "bond_profile_history"

def test_builder_does_not_hide_non_missing_table_database_errors(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "broken-market-tick.db"
    with sqlite3.connect(path) as db:
        # The table exists but its schema is incompatible. This must not be
        # mistaken for an optional legacy table absence and silently skipped.
        db.execute("CREATE TABLE market_tick(ts TEXT, code TEXT)")
    builder = V1BacktestContextBuilder(str(path))
    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        builder._stock_code_as_of("123001", start)


def test_builder_classifies_naive_timestamps_as_context_contract_errors(tmp_path):
    builder = V1BacktestContextBuilder(str(tmp_path / "unused.db"))
    with pytest.raises(V1ContextContractError, match="timezone-aware"):
        builder.build(
            bond_code="123001", timeframe="5m",
            start=datetime(2026, 4, 1, 10, 0),
            end=datetime(2026, 4, 1, 10, 5, tzinfo=TZ),
            run_id="run-naive", snapshot_id="snap-naive",
        )


def test_builder_classifies_risk_resolver_exception_without_leaking_its_message(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    _db(path, [start])

    def broken_resolver(*args):
        raise RuntimeError("private risk resolver diagnostic")

    builder = V1BacktestContextBuilder(str(path), risk_state_resolver=broken_resolver)
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    with pytest.raises(V1ContextRiskStateError, match="历史风险状态解析失败") as error:
        builder.build(
            bond_code="123001", timeframe="5m", start=start,
            end=start + timedelta(minutes=5), run_id="run-risk-error",
            snapshot_id="snapshot-risk-error",
        )
    assert isinstance(error.value.__cause__, RuntimeError)
    assert "private risk resolver diagnostic" in str(error.value.__cause__)


def test_builder_rejects_malformed_latest_market_tick_mapping_instead_of_falling_back(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    _db(path, [start])
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO market_tick VALUES(?,?,?)",
            ((start + timedelta(minutes=1)).isoformat(), "123001", ""),
        )
    builder = V1BacktestContextBuilder(str(path))
    with pytest.raises(V1ContextMarketDataError, match="最新行情正股映射为空"):
        builder._stock_code_as_of("123001", start + timedelta(minutes=5))


def test_builder_rejects_malformed_profile_history_json_as_market_data_error(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE bond_profile_history(
                id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, profile_json TEXT
            )"""
        )
        db.execute(
            "INSERT INTO bond_profile_history(code,observed_at,profile_json) VALUES(?,?,?)",
            ("123001", start.isoformat(), "{invalid-json"),
        )
    builder = V1BacktestContextBuilder(str(path))
    with pytest.raises(V1ContextMarketDataError, match="无效时间戳或 JSON"):
        builder._stock_code_as_of("123001", start + timedelta(minutes=5))


@pytest.mark.parametrize(
    "risk_state",
    [
        {"estimated_loss_pct": float("nan")},
        {"estimated_loss_pct": float("inf")},
        {"estimated_loss_pct": "1.0"},
        {"estimated_loss_pct": True},
        {"": 1.0},
    ],
)
def test_builder_rejects_malformed_risk_state_values(tmp_path, risk_state):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    _db(path, [start])
    builder = V1BacktestContextBuilder(
        str(path), risk_state_resolver=lambda *args: risk_state,
    )
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    with pytest.raises(V1ContextRiskStateError, match="风险状态字段"):
        builder.build(
            bond_code="123001", timeframe="5m", start=start,
            end=start + timedelta(minutes=5), run_id="run-risk-invalid",
            snapshot_id="snapshot-risk-invalid",
        )


def test_builder_normalizes_valid_integer_risk_values_to_finite_floats(tmp_path):
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    path = tmp_path / "store.db"
    _db(path, [start])
    builder = V1BacktestContextBuilder(
        str(path), risk_state_resolver=lambda *args: {"estimated_loss_pct": 1},
    )
    builder.market = FakeMarket([Bar(start, 100, 101, 99, 100, 1000, True)])
    builder.features = FakeFeatures()
    built = builder.build(
        bond_code="123001", timeframe="5m", start=start,
        end=start + timedelta(minutes=5), run_id="run-risk-normalized",
        snapshot_id="snapshot-risk-normalized",
    )
    assert built.contexts[0].risk_state == {"estimated_loss_pct": 1.0}


def test_builder_build_many_merges_per_symbol_pit_contexts_and_next_bar_indexes(tmp_path, monkeypatch):
    from backend.strategy_v2.application.decision_runtime import DecisionContext

    builder = V1BacktestContextBuilder(str(tmp_path / "unused.db"))
    start = datetime(2026, 4, 1, 10, 0, tzinfo=TZ)
    next_bar = start + timedelta(minutes=5)
    calls = []

    def fake_build(*, bond_code, timeframe, start, end, run_id, snapshot_id,
                   index_code=None, strategy_expressions=None):
        calls.append(bond_code)
        context = DecisionContext(
            run_id=run_id, snapshot_id=snapshot_id, symbol=bond_code,
            timeframe=timeframe, as_of=start, bar_timestamp=start,
            closed_bar=True, features={"bond_price": 100, "__meta__": {}},
            execution_mode="backtest",
        )
        future = ExecutionBar(
            next_bar, 100, 101, 99, 100, 1000, True, False, 120, 80,
            True, True, True, volume_unit="手", volume_multiplier=10,
            bar_open_timestamp=start,
        )
        return BuiltBacktestInputs(
            contexts=(context,), future_bars_by_timestamp={start: (future,)},
            provenance={"read_only": True, "no_current_state_backfill": True, "point_in_time": True,
                        "start": start.isoformat(), "end": end.isoformat(), "stock_code": "000001"},
        )

    monkeypatch.setattr(builder, "build", fake_build)
    result = builder.build_many(
        bond_codes=["113001", "123001"], timeframe="5m", start=start,
        end=next_bar, run_id="multi-run", snapshot_id="multi-snapshot",
    )

    assert calls == ["113001", "123001"]
    assert [(item.symbol, item.bar_timestamp) for item in result.contexts] == [
        ("113001", start), ("123001", start),
    ]
    assert result.future_bars_by_symbol_timestamp[("113001", start)][0].timestamp == next_bar
    assert result.future_bars_by_symbol_timestamp[("123001", start)][0].timestamp == next_bar
    assert len(result.future_bars_by_timestamp[start]) == 2
    assert result.provenance["symbol_count"] == 2
    assert result.provenance["point_in_time"] is True


@pytest.mark.parametrize("codes", [[], ["123001", "123001"], ["12301"], ["123001"] * 11])
def test_builder_build_many_rejects_invalid_fixed_universe(tmp_path, monkeypatch, codes):
    builder = V1BacktestContextBuilder(str(tmp_path / "unused.db"))
    monkeypatch.setattr(builder, "build", lambda **kwargs: pytest.fail("invalid universe must be rejected before reads"))
    with pytest.raises(V1ContextContractError):
        builder.build_many(
            bond_codes=codes, timeframe="5m",
            start=datetime(2026, 4, 1, 10, 0, tzinfo=TZ),
            end=datetime(2026, 4, 1, 10, 5, tzinfo=TZ),
            run_id="multi-run", snapshot_id="multi-snapshot",
        )
