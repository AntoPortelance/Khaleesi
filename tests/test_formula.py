import pytest

from khaleesi.formula import FormulaError, apply_formula, is_valid_formula


@pytest.mark.parametrize(
    ("formula", "raw", "value"),
    [
        ("", 3.3, 3.3),
        ("x", 1.5, 1.5),
        ("x * 2.5 - 1", 2.0, 4.0),
        ("(x - 0.5) * 250 / 4", 2.5, 125.0),
        ("-x + 10", 4.0, 6.0),
        ("1 / (x + 1)", 1.0, 0.5),
    ],
)
def test_a_formula_converts_the_raw_reading(formula: str, raw: float, value: float) -> None:
    assert apply_formula(formula, raw) == pytest.approx(value)


@pytest.mark.parametrize(
    "formula", ["__import__('os')", "x ** 2", "y + 1", "abs(x)", "x if x else 1", "'a'", "True"]
)
def test_a_formula_outside_the_allowed_syntax_is_never_applied(formula: str) -> None:
    assert not is_valid_formula(formula)
    with pytest.raises(FormulaError):
        apply_formula(formula, 1.0)


def test_a_division_by_zero_is_reported() -> None:
    with pytest.raises(FormulaError, match="division by zero"):
        apply_formula("10 / (x - 2)", 2.0)


def test_an_overflow_gives_infinity_which_the_acquisition_marks_invalid() -> None:
    assert apply_formula("x * 1e300", 1e300) == float("inf")
