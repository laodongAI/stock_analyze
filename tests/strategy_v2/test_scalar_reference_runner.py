"""Contract tests proving the scalar oracle remains independent of batch orchestration."""
from inspect import getsource

from backend.strategy_v2.application.backtest_runner import BacktestRunner
from tests.strategy_v2.scalar_reference_runner import (
    SCALAR_REFERENCE_BASELINE_COMMIT,
    ScalarReferenceBacktestRunner,
)


def test_scalar_reference_is_not_the_current_runner():
    assert ScalarReferenceBacktestRunner is not BacktestRunner
    assert not issubclass(ScalarReferenceBacktestRunner, BacktestRunner)
    assert SCALAR_REFERENCE_BASELINE_COMMIT == "8115d03427da64f1561508d0d40688c32d4dba9d"


def test_scalar_reference_keeps_pre_batch_per_bar_orchestration():
    source = getsource(ScalarReferenceBacktestRunner.run)
    assert "self.engine.process_bar(" in source
    assert "evaluate_batch(" not in source
    assert "evaluate_context(" not in source
    assert "execute_decision(" not in source


def test_scalar_reference_does_not_import_current_runner():
    import tests.strategy_v2.scalar_reference_runner as reference_module

    source = getsource(reference_module)
    assert "from backend.strategy_v2.application.backtest_runner import BacktestRunner" not in source
    assert "class ScalarReferenceBacktestRunner:" in source
