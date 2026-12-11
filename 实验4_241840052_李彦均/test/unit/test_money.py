from decimal import Decimal, localcontext

import pytest

from mealdesk.domain import BusinessError, money


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("0", 0), ("0.01", 1), ("1.2", 120), ("1.2300", 123),
        ("999999", 99999900), (" 12.34 ", 1234), ("-0.00", 0),
        ("1e2", 10000), (12, 1200), (Decimal("3.45"), 345),
    ],
)
def test_money_returns_integer_cents(amount, expected):
    actual = money(amount)
    assert type(actual) is int
    assert actual == expected


@pytest.mark.parametrize(
    ("amount", "message"),
    [
        ("-0.01", "金额须在"), ("999999.01", "金额须在"),
        ("NaN", "金额须在"), ("Infinity", "金额须在"),
        ("", "请输入合法金额"), ("abc", "请输入合法金额"),
        ("1.001", "金额最多两位小数"),
        ("1.00000000000000000000000000001", "金额最多两位小数"),
        ("1e-1000000", "金额最多两位小数"),
    ],
)
def test_money_rejects_invalid_amounts(amount, message):
    with pytest.raises(BusinessError, match=message):
        money(amount)


def test_money_ignores_callers_decimal_precision():
    with localcontext() as context:
        context.prec = 4
        assert money("1234.56") == 123456
