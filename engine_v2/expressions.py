"""The integer DSL: the same syntax and names are checked on load and on evaluation."""
from __future__ import annotations

import ast
from collections.abc import Collection, Mapping
from functools import lru_cache
from operator import add, mul, sub

from engine_v2.arithmetic import ceil_div


class SpecError(RuntimeError):
    """规则数据不符合规格。"""


_BINARY = {
    ast.Add: add, ast.Sub: sub, ast.Mult: mul,
    ast.Div: lambda a, b: ceil_div(a, b) if b else 0,
    ast.FloorDiv: lambda a, b: ceil_div(a, b) if b else 0,
    ast.Mod: lambda a, b: a % b if b else 0,
}


@lru_cache(maxsize=1024)
def _parse(expr: str) -> tuple[ast.expr, frozenset[str]]:
    try:
        tree = ast.parse(expr.strip(), mode="eval").body
    except (SyntaxError, ValueError) as exc:
        raise SpecError(f"数值表达式语法错误：{expr!r}") from exc
    names: set[str] = set()

    def check(node: ast.expr) -> None:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return
        if isinstance(node, ast.Name):
            names.add(node.id)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            check(node.operand)
            return
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            check(node.left)
            check(node.right)
            return
        raise SpecError(f"表达式里出现不允许的写法：{expr!r}")

    check(tree)
    return tree, frozenset(names)


def expression_names(expr: str | int) -> frozenset[str]:
    if type(expr) is int:
        return frozenset()
    if not isinstance(expr, str):
        raise SpecError(f"数值表达式须为整数或字符串：{expr!r}")
    return _parse(expr)[1]


def validate_expr(expr: str | int, names: Collection[str] = (), *, allow_x: bool = True) -> None:
    unknown = expression_names(expr).difference(names, ("X",) if allow_x else ())
    if unknown:
        raise SpecError(f"数值表达式有未登记的名字：{', '.join(sorted(unknown))}（{expr!r}）")


def eval_expr(expr: str | int, x: int, extra: Mapping[str, int] | None = None) -> int:
    """整数／X／显式传入的数值；两种除号均按总则向上取整。"""
    if type(expr) is int:
        return expr
    values = extra or {}
    validate_expr(expr, values.keys())
    tree, _ = _parse(expr)

    def walk(node: ast.expr) -> int:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return x if node.id == "X" else values[node.id]
        if isinstance(node, ast.UnaryOp):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        assert isinstance(node, ast.BinOp)  # 已由 _parse 限定语法。
        return _BINARY[type(node.op)](walk(node.left), walk(node.right))

    return walk(tree)
