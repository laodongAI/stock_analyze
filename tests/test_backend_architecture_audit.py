"""Smoke tests for the static import-graph audit utility."""
import importlib.util
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUDIT_SCRIPT = PROJECT_ROOT / "scripts" / "audit_backend_imports.py"


def test_import_graph_audit_parses_project_sources_without_errors():
    spec = importlib.util.spec_from_file_location("audit_backend_imports", AUDIT_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    report = module.build_report()

    assert report["file_count"] > 100
    assert report["module_count"] > 100
    assert report["parse_errors"] == []
    assert report["edge_count"] > 100
    assert report["transitional_import_edge_count"] > 0
