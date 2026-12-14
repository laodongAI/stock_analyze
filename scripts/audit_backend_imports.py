"""Generate a static Python import graph and transitional-layer report.

Run from the repository root:
    python scripts/audit_backend_imports.py
    python scripts/audit_backend_imports.py --output data_cache/reports/backend_import_graph.json

This is a static AST inventory. It does not import project modules or execute application code.
"""
from __future__ import annotations

import argparse
import ast
import json
from collections import defaultdict
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
SCAN_ROOTS = (
    BACKEND_ROOT,
    PROJECT_ROOT / "tests",
    PROJECT_ROOT / "scripts",
)
ROOT_ENTRYPOINTS = (PROJECT_ROOT / "main.py", PROJECT_ROOT / "main_fastapi.py")


def _module_name(path: Path, root: Path) -> str:
    relative = path.relative_to(root).with_suffix("")
    parts = list(relative.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _source_files() -> list[Path]:
    files: set[Path] = set()
    for root in SCAN_ROOTS:
        if root.exists():
            files.update(
                path for path in root.rglob("*.py")
                if "__pycache__" not in path.parts and "dist" not in path.parts
            )
    files.update(path for path in ROOT_ENTRYPOINTS if path.is_file())
    return sorted(files)


def _module_index(files: list[Path]) -> tuple[dict[Path, str], set[str]]:
    by_path: dict[Path, str] = {}
    modules: set[str] = set()
    for path in files:
        if path.is_relative_to(BACKEND_ROOT):
            name = _module_name(path, BACKEND_ROOT)
        elif path.is_relative_to(PROJECT_ROOT / "tests"):
            name = "tests." + _module_name(path, PROJECT_ROOT / "tests")
        elif path.is_relative_to(PROJECT_ROOT / "scripts"):
            name = "scripts." + _module_name(path, PROJECT_ROOT / "scripts")
        else:
            name = path.stem
        by_path[path] = name
        if name:
            modules.add(name)
    return by_path, modules


def _resolve_local(name: str, modules: set[str]) -> str | None:
    candidate = name.removeprefix("backend.")
    if candidate in modules:
        return candidate
    if any(module.startswith(candidate + ".") for module in modules):
        return candidate
    return None


def _imports_for(path: Path, current: str, modules: set[str]) -> list[dict[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = current if path.name == "__init__.py" else current.rpartition(".")[0]
    imports: list[dict[str, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _resolve_local(alias.name, modules)
                if resolved:
                    imports.append({"module": resolved, "kind": "import"})
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                trim = max(0, node.level - 1)
                if trim:
                    parts = parts[:-trim]
                base = ".".join(parts + ([base] if base else []))
            resolved = _resolve_local(base, modules) if base else None
            if resolved:
                imports.append({"module": resolved, "kind": "from"})
            for alias in node.names:
                if alias.name == "*":
                    continue
                child = _resolve_local(f"{base}.{alias.name}" if base else alias.name, modules)
                if child and child != resolved:
                    imports.append({"module": child, "kind": "from-submodule"})

    unique = {(item["module"], item["kind"]) for item in imports}
    return [{"module": module, "kind": kind} for module, kind in sorted(unique)]


def _strongly_connected_components(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indexes: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    components: list[list[str]] = []

    def visit(node: str) -> None:
        nonlocal index
        indexes[node] = index
        lowlinks[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for target in graph.get(node, set()):
            if target not in indexes:
                visit(target)
                lowlinks[node] = min(lowlinks[node], lowlinks[target])
            elif target in on_stack:
                lowlinks[node] = min(lowlinks[node], indexes[target])
        if lowlinks[node] == indexes[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1 or node in graph.get(node, set()):
                components.append(sorted(component))

    for node in graph:
        if node not in indexes:
            visit(node)
    return sorted(components)


def build_report() -> dict[str, Any]:
    files = _source_files()
    by_path, modules = _module_index(files)
    graph: dict[str, set[str]] = defaultdict(set)
    edges: list[dict[str, str]] = []
    parse_errors = []

    for path, source_module in by_path.items():
        try:
            imports = _imports_for(path, source_module, modules)
        except (SyntaxError, UnicodeDecodeError) as exc:
            parse_errors.append({"file": str(path.relative_to(PROJECT_ROOT)), "error": str(exc)})
            continue
        for item in imports:
            target = item["module"]
            graph[source_module].add(target)
            edges.append({
                "source": source_module,
                "target": target,
                "kind": item["kind"],
                "file": str(path.relative_to(PROJECT_ROOT)),
            })

    transitional = [
        edge for edge in edges
        if edge["target"].split(".")[0] in {"server", "stock_analysis", "strategy_v2"}
    ]
    return {
        "source_roots": [str(root.relative_to(PROJECT_ROOT)) for root in SCAN_ROOTS],
        "module_count": len(modules),
        "file_count": len(files),
        "edge_count": len(edges),
        "parse_errors": parse_errors,
        "cycles": _strongly_connected_components(graph),
        "transitional_import_edge_count": len(transitional),
        "transitional_import_edges": transitional,
        "edges": sorted(edges, key=lambda edge: (edge["source"], edge["target"], edge["kind"])),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Optional JSON report path; omit to print a compact summary only")
    args = parser.parse_args()
    report = build_report()
    if args.output:
        output = Path(args.output)
        if not output.is_absolute():
            output = PROJECT_ROOT / output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Import graph report written to: {output}")
    print(
        f"files={report['file_count']} modules={report['module_count']} "
        f"edges={report['edge_count']} cycles={len(report['cycles'])} "
        f"transitional_imports={report['transitional_import_edge_count']} "
        f"parse_errors={len(report['parse_errors'])}"
    )
    return 1 if report["parse_errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
