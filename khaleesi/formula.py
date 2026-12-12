"""Checks and applies sensor conversion formulas such as ``x * 2.5 - 1``, without ``eval``.

A formula may only use ``x`` (the raw reading), numbers, + - * / and parentheses. It is
parsed into a syntax tree whose every node is checked against that list. Applying it walks
the same checked tree, so nothing outside that list can ever run.
"""

import ast
import operator
from functools import lru_cache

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

_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class FormulaError(ValueError):
    """The formula is not valid, or cannot be applied to this reading."""


@lru_cache(maxsize=256)
def _parse(formula: str) -> ast.Expression | None:
    """Returns the checked syntax tree, or None when the formula is not allowed."""
    if len(formula) > MAX_FORMULA_LENGTH:
        return None
    try:
        tree = ast.parse(formula, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            return None
        if isinstance(node, ast.Name) and node.id != "x":
            return None
        if isinstance(node, ast.Constant) and (
            isinstance(node.value, bool) or not isinstance(node.value, (int, float))
        ):
            return None
    return tree


def is_valid_formula(formula: str) -> bool:
    return _parse(formula) is not None


def _evaluate(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return x
    if isinstance(node, ast.UnaryOp):
        return _UNARY[type(node.op)](_evaluate(node.operand, x))
    if isinstance(node, ast.BinOp):
        left, right = _evaluate(node.left, x), _evaluate(node.right, x)
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise FormulaError("division by zero")
            return left / right
        return _BINARY[type(node.op)](left, right)
    raise FormulaError(f"unexpected {type(node).__name__}")  # excluded by _parse


def apply_formula(formula: str, x: float) -> float:
    """Converts a raw reading. An empty formula keeps the raw value.

    Raises FormulaError for a formula that is not allowed or that divides by zero.
    """
    if not formula:
        return x
    tree = _parse(formula)
    if tree is None:
        raise FormulaError("this formula is not allowed")
    try:
        return _evaluate(tree.body, x)
    except (OverflowError, RecursionError) as error:
        raise FormulaError(str(error)) from error
