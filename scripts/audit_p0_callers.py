"""Generate static P0 caller evidence from repository root. Requires ripgrep."""
import ast
import csv
from pathlib import Path
import subprocess

TARGETS = {"SQLitePaperAccountRepository", "LegacyFusionPaperExecutionGateway",
           "FusionPaperExecutionService"}
EXTRA = {"apply_paper_exit_fill", "record_paper_no_fill", "expire_pending_paper_orders",
         "scan_approved_signals_once", "monitor_paper_exits_once", "match_pending_paper_orders_once",
         "RealtimePaperAdapter", "UnifiedExecutionEngine", "paper_account_repository"}


def main():
    out = Path("docs/p0-evidence")
    out.mkdir(exist_ok=True)
    names = TARGETS | EXTRA
    for path in Path("backend").rglob("*.py"):
        source = path.read_text(encoding="utf-8-sig")
        if any("class " + name in source for name in TARGETS):
            for cls in ast.parse(source).body:
                if isinstance(cls, ast.ClassDef) and cls.name in TARGETS:
                    names.update(f.name for f in cls.body if isinstance(f, ast.FunctionDef)
                                 and not f.name.startswith(("_", "get_", "list_")))
    pattern = "|".join(sorted(names))
    args = ["rg", "--sort", "path", "-n", "--glob", "*.py", pattern, "."]
    hits = subprocess.check_output(args).decode("utf8").splitlines()
    files = sorted({Path(line.split(":", 1)[0]) for line in hits})
    (out / "symbols.txt").write_text("rg --sort path -n --glob '*.py' '" + pattern +
                                     "' .\n" + "\n".join(hits) + "\n", encoding="utf8")
    with (out / "calls.csv").open("w", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["symbol", "file", "line", "scope", "kind", "expression"])
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = ast.unparse(node.func).split(".")[-1]
                    kind = "call"
                    if name == "getattr" and len(node.args) > 1:
                        name = getattr(node.args[1], "value", None)
                        kind = "reflection"
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name, kind = node.name, "definition"
                else:
                    continue
                if name not in names:
                    continue
                scope = []
                parent = parents.get(node)
                while parent:
                    if isinstance(parent, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        scope.append(parent.name)
                    parent = parents.get(parent)
                writer.writerow([name, path.as_posix(), node.lineno, ".".join(reversed(scope)),
                                 kind, ast.unparse(node) if kind != "definition" else name])


if __name__ == "__main__":
    main()
