"""Inventory arithmetic in engine_v2 and its checked-in structured input.

Run from the repo: python sim/probes/rework181/audit_v2_rounding.py
"""
from __future__ import annotations

import ast
import json
import tomllib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CORE = ROOT / "engine_v2"
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
ARITHMETIC = (ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.LShift, ast.RShift)
CALCULATORS = {"ceil", "ceil_div", "ceil_share", "ceil_sqrt", "isqrt", "sqrt", "floor", "round", "divmod",
               "Fraction", "Decimal", "float", "int", "pow", "truediv", "floordiv", "_scaled"}


def scan_source() -> None:
    files = sorted(CORE.rglob("*.py"))
    conversions = Counter()
    print(f"Python: {len(files)} files (including acceptance and docs loaders)")
    for file in files:
        path = file.relative_to(ROOT)
        tree = ast.parse(file.read_text(encoding="utf-8"))
        functions = [n for n in ast.walk(tree) if isinstance(n, FUNCS)]
        for node in sorted(ast.walk(tree), key=lambda n: getattr(n, 'lineno', 0)):
            if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ARITHMETIC):
                right = node.right if isinstance(node, ast.BinOp) else node.value
                if isinstance(node.op, ast.Div) and isinstance(right, ast.Constant) and isinstance(right.value, str):
                    continue  # Path / "child"
                if isinstance(node.op, ast.Pow) and isinstance(right, ast.Constant) and right.value == 2:
                    continue  # an integer square, no fractional exponent
            elif isinstance(node, ast.Call):
                name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
                if name not in CALCULATORS:
                    continue
                if name == 'int':
                    conversions[path] += 1
            elif not (isinstance(node, ast.Constant) and isinstance(node.value, (float, complex))):
                continue
            owner = max((fn for fn in functions if fn.lineno <= node.lineno <= fn.end_lineno),
                        key=lambda fn: fn.lineno, default=None)
            print(f"  {path}:{node.lineno} {owner.name if owner else '<module>'}: {ast.unparse(node)}")
    print("int() conversion counts (inspect the listed operands):", dict(sorted((str(p), n) for p, n in conversions.items())))


def scan_data() -> None:
    def visit(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, f"{path}.{key}")
        elif isinstance(value, list):
            for i, child in enumerate(value):
                visit(child, f"{path}[{i}]")
        elif isinstance(value, float) or path.endswith((".random_total", ".fixed_total.field", ".times",
                                                       ".damage_per_durability", ".mutation_immunity_interval")):
            print(f"  {path} = {value!r}")
        elif isinstance(value, str):
            try:
                tree = ast.parse(value, mode="eval")
            except SyntaxError:
                return
            if any((isinstance(n, ast.BinOp) and isinstance(n.op, ARITHMETIC))
                   or (isinstance(n, ast.Call) and getattr(n.func, 'id', None) in CALCULATORS)
                   for n in ast.walk(tree)):
                print(f"  {path} = {value!r}")

    files = sorted((CORE / "data").rglob("*.json"))
    print(f"Data: {len(files)} v2 JSON files plus the two event TOMLs")
    for file in files:
        visit(json.loads(file.read_text(encoding="utf-8")), str(file.relative_to(ROOT)))
    for name in ("lethal_events", "special_events"):
        path = ROOT / "data" / "rules" / f"{name}.toml"
        with path.open("rb") as source:
            for event in tomllib.load(source)["event"]:
                visit(event, f"{path.relative_to(ROOT)}:{event['id']}")


if __name__ == "__main__":
    scan_source()
    scan_data()
