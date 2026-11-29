"""The evaluator and its supporting modules must stay free of infrastructure imports."""

import ast
from pathlib import Path

import pytest

PURE = ["domain", "fields", "context", "definition", "endpoint_check", "evaluator", "strictjson"]
ALLOWED_STDLIB = {"__future__", "collections", "dataclasses", "enum", "functools", "itertools", "json", "math", "re",
                  "typing", "uuid"}
ROOT = Path(__file__).resolve().parents[2] / "app" / "policies"


def imports(module: str) -> set[str]:
    tree = ast.parse((ROOT / f"{module}.py").read_text())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(("." * node.level) + (node.module or ""))
    return found


@pytest.mark.parametrize("module", PURE)
def test_pure_modules_import_only_the_standard_library_and_pure_siblings(module):
    for name in imports(module):
        if name.startswith("app.policies."):
            assert name.split(".")[2] in PURE, f"{module} imports non-pure {name}"
        else:
            assert name.split(".")[0] in ALLOWED_STDLIB, f"{module} imports {name}"


@pytest.mark.parametrize("module", PURE)
def test_pure_modules_do_no_io_logging_or_async(module):
    tree = ast.parse((ROOT / f"{module}.py").read_text())
    for node in ast.walk(tree):
        assert not isinstance(node, (ast.Await, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith)), module
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):  # builtins that perform I/O or run code (re.compile is fine)
                assert node.func.id not in {"open", "print", "input", "exec", "eval", "compile", "__import__"}, (
                    f"{module} calls {node.func.id}")
            else:
                assert getattr(node.func, "attr", "") not in {"getLogger", "getenv"}, module
