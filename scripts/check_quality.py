"""Check local source without importing WATT or opening an Authoring project."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import subprocess
import sys
import tokenize

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
MUTABLE_LITERALS = (ast.List, ast.Set, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp)
MUTABLE_FACTORIES = {"list", "set", "dict", "bytearray", "defaultdict", "deque"}
ENTRY_LIMITS = {
    ("webui/runtime.py", "_execute_worker"): 15,
    ("tools/p4_asset_diff/tool.py", "_scan"): 15,
}


def source_paths(root):
    if (root / ".git").exists():
        raw = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py"], cwd=root,
        )
        return sorted({root / name for name in raw.decode("utf-8").split("\0") if name})
    # Source archives have no Git index. Skip generated output and local environments.
    excluded = {"dist", "build", "release", "venv", "node_modules", "__pycache__"}
    return sorted(
        path for path in root.rglob("*.py")
        if not any(part.startswith(".") or part in excluded for part in path.relative_to(root).parts)
    )


def mutable(expr, names):
    if isinstance(expr, MUTABLE_LITERALS):
        return True
    if isinstance(expr, ast.Name):
        return expr.id in names
    if isinstance(expr, ast.Tuple):
        return any(mutable(item, names) for item in expr.elts)
    if isinstance(expr, ast.Call):
        return getattr(expr.func, "id", getattr(expr.func, "attr", None)) in MUTABLE_FACTORIES
    return False


def broad(expr):
    if expr is None:
        return True
    if isinstance(expr, ast.Tuple):
        return any(broad(item) for item in expr.elts)
    return getattr(expr, "id", getattr(expr, "attr", None)) in {"BaseException", "Exception"}


def empty_statement(node):
    return isinstance(node, ast.Pass) or (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    )


def branch_count(function):
    """Stable local estimate, counting loops, conditions, handlers and short circuit operators."""
    total = 1
    for node in ast.walk(function):
        if isinstance(node, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler)):
            total += 1
        elif isinstance(node, ast.BoolOp):
            total += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            total += 1 + len(node.ifs)
        elif isinstance(node, ast.Match):
            total += max(len(node.cases) - 1, 0)
    return total


def scope_checks(body, inherited):
    names = set(inherited)
    functions = set()
    for node in body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if mutable(node.value, names):
                        names.add(target.id)
                    else:
                        names.discard(target.id)
        if isinstance(node, ast.ClassDef):
            yield from scope_checks(node.body, names)
        if not isinstance(node, FUNCTIONS):
            continue
        for default in node.args.defaults + node.args.kw_defaults:
            if isinstance(default, ast.Name) and default.id in names:
                yield default.lineno, f"shared mutable default {default.id}"
        decorators = {ast.unparse(item) for item in node.decorator_list}
        if not decorators.intersection({"overload", "typing.overload"}):
            accessors = {f"{node.name}.{kind}" for kind in ("setter", "deleter", "getter")}
            if node.name in functions and not decorators.intersection(accessors):
                yield node.lineno, f"duplicate definition of {node.name}"
            functions.add(node.name)
        params = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        shadowed = {arg.arg for arg in params if arg}
        yield from scope_checks(node.body, names - shadowed)


def issues(source, filename):
    tree = ast.parse(source, filename=filename)
    for number, line in enumerate(source.splitlines(), 1):
        if len(line.rstrip()) > 120:
            yield number, "line exceeds 120 characters"
    yield from scope_checks(tree.body, set())
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and broad(node.type) and all(map(empty_statement, node.body)):
            yield node.lineno, "empty broad exception handler"
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            for default in node.args.defaults + node.args.kw_defaults:
                if mutable(default, set()):
                    yield default.lineno, "mutable default argument"
        if isinstance(node, FUNCTIONS):
            limit = ENTRY_LIMITS.get((filename, node.name))
            if limit is not None and (count := branch_count(node)) > limit:
                yield node.lineno, f"{node.name} branch count {count} exceeds {limit}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="Python files, default to the source tree")
    args = parser.parse_args(argv)
    paths = args.files or source_paths(ROOT)
    checked = errors = 0
    for path in paths:
        if not args.files and not path.exists():
            continue  # A deletion still tracked by Git.
        path = path.resolve()
        filename = (path.relative_to(ROOT) if path.is_relative_to(ROOT) else path).as_posix()
        try:
            with tokenize.open(path) as stream:
                findings = list(issues(stream.read(), filename))
        except (SyntaxError, UnicodeError, OSError) as exc:
            findings = [(getattr(exc, "lineno", None) or 1, str(exc))]
        for line, detail in sorted(findings):
            print(f"{filename}:{line}: {detail}", file=sys.stderr)
        checked += 1
        errors += len(findings)
    print(f"Checked {checked} Python files, {errors} issues")
    return int(bool(errors) or not checked)


if __name__ == "__main__":
    raise SystemExit(main())
