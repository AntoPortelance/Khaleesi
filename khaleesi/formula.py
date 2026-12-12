"""Checks sensor conversion formulas such as ``x * 2.5 - 1``. Nothing is ever evaluated here.

A formula may only use ``x`` (the raw reading), numbers, + - * / and parentheses. It is
parsed into a syntax tree whose every node is checked against that list, never passed to
``eval``.
"""

import ast

MAX_FORMULA_LENGTH = 200

_ALLOWED_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.UAdd,
    ast.USub,
    ast.Constant,
    ast.Name,
    ast.Load,
)


def is_valid_formula(formula: str) -> bool:
    if len(formula) > MAX_FORMULA_LENGTH:
        return False
    try:
        tree = ast.parse(formula, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            return False
        if isinstance(node, ast.Name) and node.id != "x":
            return False
        if isinstance(node, ast.Constant) and (
            isinstance(node.value, bool) or not isinstance(node.value, (int, float))
        ):
            return False
    return True
