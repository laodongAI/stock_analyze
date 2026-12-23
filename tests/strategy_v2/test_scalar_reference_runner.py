"""Contract tests proving the scalar oracle remains independent of batch orchestration."""
from inspect import getsource

from backend.strategy_v2.application.backtest_runner import BacktestRunner
import scalar_reference_engine as reference_engine_module
import scalar_reference_runner as reference_runner_module
from scalar_reference_runner import (
    SCALAR_REFERENCE_BASELINE_COMMIT,
    ScalarReferenceBacktestRunner,
)
from scalar_reference_engine import (
    SCALAR_ENGINE_BASELINE_COMMIT,
    ScalarReferenceExecutionEngine,
)


def test_scalar_reference_is_not_the_current_runner_or_engine():
    from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine

    assert ScalarReferenceBacktestRunner is not BacktestRunner
    assert not issubclass(ScalarReferenceBacktestRunner, BacktestRunner)
    assert ScalarReferenceExecutionEngine is not UnifiedExecutionEngine
    assert not issubclass(ScalarReferenceExecutionEngine, UnifiedExecutionEngine)
    assert SCALAR_REFERENCE_BASELINE_COMMIT == "8115d03427da64f1561508d0d40688c32d4dba9d"
    assert SCALAR_ENGINE_BASELINE_COMMIT == SCALAR_REFERENCE_BASELINE_COMMIT
    assert "ScalarReferenceExecutionEngine(" in getsource(ScalarReferenceBacktestRunner.__init__)


def test_scalar_reference_keeps_pre_batch_per_bar_orchestration():
    source = getsource(ScalarReferenceBacktestRunner.run)
    assert "self.engine.process_bar(" in source
    assert "evaluate_batch(" not in source
    assert "evaluate_context(" not in source
    assert "execute_decision(" not in source


def test_scalar_reference_engine_keeps_historical_direct_decision_path():
    source = getsource(ScalarReferenceExecutionEngine.process_bar)
    assert "self.runtime.evaluate(context)" in source
    assert "self.evaluate_context(" not in source
    assert "self.execute_decision(" not in source


def test_reference_modules_do_not_import_current_runner_or_engine():
    runner_source = getsource(reference_runner_module)
    engine_source = getsource(reference_engine_module)
    assert "from backend.strategy_v2.application.backtest_runner import BacktestRunner" not in runner_source
    assert "from backend.strategy_v2.application.unified_engine import UnifiedExecutionEngine" not in runner_source
    assert "class ScalarReferenceBacktestRunner:" in runner_source
    assert "class ScalarReferenceExecutionEngine:" in engine_source
