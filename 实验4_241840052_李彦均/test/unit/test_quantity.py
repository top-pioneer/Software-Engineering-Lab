import pytest

from mealdesk.domain import BusinessError, Inventory, positive_int


@pytest.mark.parametrize("quantity", ["1" * 4301, 10**4300], ids=["long-text", "large-integer"])
def test_oversized_quantity_raises_business_error(quantity):
    with pytest.raises(BusinessError):
        positive_int(quantity)


@pytest.mark.parametrize(("quantity", "expected"), [("００１", 1), ("0002", 2), (100000, 100000)])
def test_existing_quantity_forms(quantity, expected):
    assert positive_int(quantity) == expected


@pytest.mark.parametrize("quantity", [True, False, 0, -1, "1.5", "", "1_0", 100001])
def test_invalid_quantity(quantity):
    with pytest.raises(BusinessError):
        positive_int(quantity)


@pytest.mark.parametrize(
    ("operation", "quantity", "expected"),
    [
        ("lock", 2, (0, 5)), ("lock", "2", (0, 5)),
        ("release", 3, (5, 0)), ("release", "3", (5, 0)),
        ("deduct", 3, (2, 0)), ("deduct", "3", (2, 0)),
    ],
)
def test_inventory_uses_normalized_quantity(operation, quantity, expected):
    inventory = Inventory(2, 3)
    getattr(inventory, operation)(quantity)
    assert (inventory.available, inventory.locked) == expected


@pytest.mark.parametrize(("operation", "quantity"), [("lock", 3), ("release", 4), ("deduct", 4)])
def test_inventory_rejects_overdraw_without_mutation(operation, quantity):
    inventory = Inventory(2, 3)
    with pytest.raises(BusinessError):
        getattr(inventory, operation)(quantity)
    assert (inventory.available, inventory.locked) == (2, 3)
