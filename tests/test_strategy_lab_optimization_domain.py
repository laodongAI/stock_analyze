from dataclasses import dataclass
from types import SimpleNamespace

import pandas as pd
import pytest

from domains.strategy.optimization import (
    build_walk_forward_folds,
    format_return_pct,
    iter_parameter_grid,
    neighboring_parameters,
    parameter_key,
    score_training_result,
    split_market_data,
)


@dataclass
class Param:
    values: tuple
    default: object


class Spec:
    params = {"window": Param((3, 5, 7), 5), "threshold": Param((1, 2), 1)}

    def defaults(self):
        return {key: item.default for key, item in self.params.items()}


def bars(count=120):
    return pd.DataFrame({
        "datetime": pd.date_range("2026-01-01", periods=count, freq="min"),
        "close": range(count),
    })


def test_parameter_grid_is_reproducible_and_starts_with_defaults():
    spec = Spec()
    first = iter_parameter_grid(spec, max_evals=3)
    second = iter_parameter_grid(spec, max_evals=3)
    assert first == second
    assert first[0] == spec.defaults()
    assert len(first) == 3


def test_shared_market_split_uses_common_boundary_and_embargo():
    data = {"A": bars(), "B": bars().iloc[10:].reset_index(drop=True)}
    cuts = split_market_data(data, 0.6, embargo_bars=2)
    assert set(cuts) == {"A", "B"}
    assert cuts["A"]["train_end"] == cuts["A"]["test_start"] - 2
    assert cuts["B"]["train_end"] == cuts["B"]["test_start"] - 2


def test_walk_forward_folds_are_expanding_and_non_overlapping():
    folds = build_walk_forward_folds({"A": bars(160)}, n_splits=3, initial_train_ratio=0.5)
    assert len(folds) == 3
    previous_end = None
    for fold in folds:
        cut = fold["cuts"]["A"]
        assert cut["train_end"] < cut["test_start"] < cut["test_end"]
        if previous_end is not None:
            assert cut["test_start"] >= previous_end
        previous_end = cut["test_end"]


def test_score_neighbors_keys_and_formatting():
    assert score_training_result({"n": 4, "t_stat": 3.0}, 5) == -9.9
    assert score_training_result({"n": 5, "t_stat": 3.0}, 5) == 3.0
    assert parameter_key({"b": 2, "a": 1}) == (("a", 1), ("b", 2))
    assert neighboring_parameters(Spec(), {"window": 5, "threshold": 1}) == [
        {"window": 3, "threshold": 1},
        {"window": 7, "threshold": 1},
        {"window": 5, "threshold": 2},
    ]
    assert format_return_pct(None) == "-"
    assert format_return_pct(0.01234) == "1.234%"


def test_walk_forward_rejects_invalid_windows():
    with pytest.raises(ValueError):
        build_walk_forward_folds({"A": bars()}, n_splits=1)


def test_full_parameter_grid_starts_with_defaults_and_keeps_all_candidates():
    spec = Spec()
    combos = iter_parameter_grid(spec, max_evals=10)

    assert combos[0] == spec.defaults()
    assert len(combos) == 6
    assert {tuple(sorted(item.items())) for item in combos} == {
        tuple(sorted({"window": window, "threshold": threshold}.items()))
        for window in (3, 5, 7)
        for threshold in (1, 2)
    }
