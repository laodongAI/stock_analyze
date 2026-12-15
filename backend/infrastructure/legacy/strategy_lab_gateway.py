"""Infrastructure adapter for the historical V1 strategy-lab module."""
from __future__ import annotations

from typing import Any


class LegacyStrategyLabGateway:
    """Expose the legacy strategy registry through an explicit Application port."""

    def __init__(self, strategy_lab_module: Any) -> None:
        self._module = strategy_lab_module

    @property
    def STRATEGIES(self) -> Any:
        return self._module.STRATEGIES

    def registry_payload(self):
        return self._module.registry_payload()

    def optimize_spec(self, *args, **kwargs):
        return self._module.optimize_spec(*args, **kwargs)

    def walk_forward_spec(self, *args, **kwargs):
        return self._module.walk_forward_spec(*args, **kwargs)

    def run_spec_multi(self, *args, **kwargs):
        return self._module.run_spec_multi(*args, **kwargs)

    def save_opt_run(self, *args, **kwargs):
        return self._module.save_opt_run(*args, **kwargs)

    def list_opt_runs(self, *args, **kwargs):
        return self._module.list_opt_runs(*args, **kwargs)


__all__ = ["LegacyStrategyLabGateway"]
