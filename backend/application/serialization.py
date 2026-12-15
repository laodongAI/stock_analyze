"""Application-level normalization for JSON-safe report payloads."""
from __future__ import annotations

import math
from typing import Any


def clean_json(value: Any) -> Any:
    """Normalize nested report values for strict JSON consumers.

    NaN/Infinity become None, numpy-like scalars become Python scalars, and
    datetime-like values become stable strings.
    """
    if isinstance(value, dict):
        return {str(key): clean_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [clean_json(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return clean_json(value.item())
        except (ValueError, AttributeError):
            return str(value)
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return value


__all__ = ["clean_json"]
