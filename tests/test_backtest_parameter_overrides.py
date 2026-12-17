from dataclasses import dataclass
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from application.services.backtest_parameters import with_parameter_overrides


@dataclass(frozen=True)
class FrozenParameters:
    stop_loss: float = 0.02
    take_profit: float = 0.0
    vol_mult: float = 1.5


class TupleParameters(NamedTuple):
    stop_loss: float
    take_profit: float


def test_parameter_overrides_preserve_frozen_dataclass_type_and_source():
    original = FrozenParameters()
    updated = with_parameter_overrides(original, stop_loss=0.03)
    assert isinstance(updated, FrozenParameters)
    assert updated.stop_loss == 0.03
    assert original.stop_loss == 0.02


def test_parameter_overrides_support_namespace_without_mutating_source():
    original = SimpleNamespace(stop_loss=0.02, take_profit=0.0, vol_mult=1.5)
    updated = with_parameter_overrides(original, stop_loss=0.04, take_profit=0.1)
    assert isinstance(updated, SimpleNamespace)
    assert updated.stop_loss == 0.04
    assert updated.take_profit == 0.1
    assert original.stop_loss == 0.02
    assert original.take_profit == 0.0


def test_parameter_overrides_support_named_tuple():
    original = TupleParameters(0.02, 0.0)
    updated = with_parameter_overrides(original, stop_loss=0.05)
    assert updated == TupleParameters(0.05, 0.0)
    assert original == TupleParameters(0.02, 0.0)


def test_parameter_overrides_reject_immutable_unsupported_objects():
    with pytest.raises(TypeError, match="does not support overriding"):
        with_parameter_overrides(object(), stop_loss=0.05)
