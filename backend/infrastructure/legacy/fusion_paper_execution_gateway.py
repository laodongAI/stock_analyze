"""Infrastructure gateway for the legacy V1 fusion paper execution module."""
from __future__ import annotations

from typing import Any


class LegacyFusionPaperExecutionGateway:
    """Expose the V1 paper ledger operations as an explicit Application port."""

    def __init__(self, fusion_live_module: Any) -> None:
        self._module = fusion_live_module

    def select_approved_variant(self, *args, **kwargs):
        return self._module.select_approved_variant(*args, **kwargs)

    def evaluate_live_candidate(self, *args, **kwargs):
        return self._module.evaluate_live_candidate(*args, **kwargs)

    def record_paper_event(self, *args, **kwargs):
        return self._module.record_paper_event(*args, **kwargs)

    def approve_live_variant(self, *args, **kwargs):
        return self._module.approve_live_variant(*args, **kwargs)

    def open_paper_position(self, *args, **kwargs):
        return self._module.open_paper_position(*args, **kwargs)

    def enqueue_paper_exit_order(self, *args, **kwargs):
        return self._module.enqueue_paper_exit_order(*args, **kwargs)

    def close_paper_position(self, *args, **kwargs):
        return self._module.close_paper_position(*args, **kwargs)

    def enqueue_paper_order(self, *args, **kwargs):
        return self._module.enqueue_paper_order(*args, **kwargs)

    def apply_paper_fill(self, *args, **kwargs):
        return self._module.apply_paper_fill(*args, **kwargs)

    def cancel_paper_order(self, *args, **kwargs):
        return self._module.cancel_paper_order(*args, **kwargs)


__all__ = ["LegacyFusionPaperExecutionGateway"]
