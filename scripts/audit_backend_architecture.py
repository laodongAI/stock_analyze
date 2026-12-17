#!/usr/bin/env python3
"""Static inventory of legacy-package imports and backend layer boundaries.

This is an audit tool, not an automatic refactor. It never rewrites source files.
"""
from __future__ import annotations

import argparse
import ast
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


LEGACY_PREFIXES = (
    "server", "stock_analysis", "strategy_v2",
    "backend.server", "backend.stock_analysis", "backend.strategy_v2",
)
LAYER_PREFIXES = (
    "app", "api", "application", "domains", "infrastructure",
    "strategy_v2", "server", "stock_analysis", "shared", "workers",
)


def layer_for(path: Path, backend_root: Path) -> str:
    try:
        relative = path.relative_to(backend_root)
    except ValueError:
        return "outside_backend"
    return relative.parts[0] if relative.parts else "backend_root"


def module_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        return ",".join(alias.name for alias in node.names)
    if isinstance(node, ast.ImportFrom):
        return node.module or ("." * node.level)
    return None


def is_legacy(name: str) -> bool:
    return any(name == prefix or name.startswith(prefix + ".")
               for prefix in LEGACY_PREFIXES)


def inspect_tree(root: Path) -> dict[str, Any]:
    root = root.resolve()
    backend = root / "backend"
    if not backend.is_dir():
        raise FileNotFoundError(f"backend directory not found under {root}")

    file_counts: Counter[str] = Counter()
    import_counts: Counter[tuple[str, str]] = Counter()
    imports: list[dict[str, Any]] = []
    syntax_errors: list[dict[str, str]] = []
    python_files = sorted(
        path for path in backend.rglob("*.py")
        if not any(part in {".venv", "venv", "__pycache__", ".pytest_cache"}
                   for part in path.relative_to(backend).parts)
    )

    for path in python_files:
        layer = layer_for(path, backend)
        file_counts[layer] += 1
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, UnicodeError, SyntaxError) as exc:
            syntax_errors.append({
                "path": str(path.relative_to(root)),
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue

        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            name = module_name(node)
            if not name:
                continue
            names = name.split(",") if isinstance(node, ast.Import) else [name]
            for imported in names:
                imported = imported.strip()
                if not is_legacy(imported):
                    continue
                import_counts[(layer, imported)] += 1
                imports.append({
                    "source_file": str(path.relative_to(root)),
                    "source_layer": layer,
                    "line": getattr(node, "lineno", None),
                    "import": imported,
                })

    by_layer: dict[str, dict[str, int]] = defaultdict(dict)
    for (layer, imported), count in sorted(import_counts.items()):
        by_layer[layer][imported] = count

    package_files = {
        name: file_counts.get(name, 0)
        for name in LAYER_PREFIXES
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "backend_python_file_count": len(python_files),
        "package_python_file_counts": package_files,
        "legacy_import_reference_count": sum(import_counts.values()),
        "legacy_imports_by_source_layer": dict(by_layer),
        "legacy_imports": imports,
        "syntax_error_count": len(syntax_errors),
        "syntax_errors": syntax_errors,
        "notes": [
            "Static AST analysis does not resolve dynamic imports, plugin loading or runtime sys.path changes.",
            "Relative imports are not treated as legacy absolute imports.",
            "Review every reported import before deleting compatibility packages.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--strict", action="store_true",
        help="Exit non-zero when syntax errors or legacy absolute imports are found",
    )
    args = parser.parse_args()
    report = inspect_tree(args.root)
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    if args.strict and (report["syntax_error_count"] or report["legacy_import_reference_count"]):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
