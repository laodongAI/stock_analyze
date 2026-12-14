from __future__ import annotations

import ast
from pathlib import Path


def test_selection_domain_has_no_application_infrastructure_or_framework_imports():
    domain = Path(__file__).parents[1] / "backend" / "domains" / "selection"
    forbidden = {
        "application", "infrastructure", "stock_analysis", "sqlite3",
        "akshare", "fastapi", "redis",
    }
    for path in domain.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not (imported & forbidden), (
            f"{path.name} imports forbidden layers: {sorted(imported & forbidden)}"
        )
