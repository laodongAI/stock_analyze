"""Safe parameter copying for injected backtest configuration objects."""
from __future__ import annotations

from copy import copy
from dataclasses import is_dataclass, replace
from typing import Any


def with_parameter_overrides(base: Any, **overrides: Any) -> Any:
    """Return a copied parameter object with selected fields overridden.

    Production configuration uses dataclasses, while application-level tests
    and integrations may inject lightweight namespace objects. Never mutate
    the shared base configuration and never call dataclasses.replace on an
    object that is not a dataclass.
    """
    if is_dataclass(base) and not isinstance(base, type):
        return replace(base, **overrides)

    named_tuple_replace = getattr(base, "_replace", None)
    if callable(named_tuple_replace):
        return named_tuple_replace(**overrides)

    try:
        result = copy(base)
    except Exception as exc:
        raise TypeError(
            f"unsupported backtest parameter object: {type(base).__name__}"
        ) from exc

    for name, value in overrides.items():
        try:
            setattr(result, name, value)
        except (AttributeError, TypeError) as exc:
            raise TypeError(
                f"backtest parameter object {type(base).__name__} "
                f"does not support overriding {name!r}"
            ) from exc
    return result


__all__ = ["with_parameter_overrides"]
