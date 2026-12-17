import pytest

from orderflow.common import store
from orderflow.common.errors import InsufficientStock
from tests.helpers import available

ORDER = "11111111-1111-1111-1111-111111111111"


def lines(**qty):
    return [{"sku": sku, "qty": amount} for sku, amount in qty.items()]


def test_reserve_takes_stock(tables, stock):
    assert store.reserve_inventory(ORDER, lines(widget=5, gadget=1)) == "RESERVED"
    assert available("widget") == 45
    assert available("gadget") == 2


def test_reserving_twice_only_takes_stock_once(tables, stock):
    store.reserve_inventory(ORDER, lines(widget=5))
    assert store.reserve_inventory(ORDER, lines(widget=5)) == "ALREADY_RESERVED"
    assert available("widget") == 45


def test_insufficient_stock_takes_nothing_at_all(tables, stock):
    # gadget only has 3, so the whole order must be rejected, including the widget line
    with pytest.raises(InsufficientStock):
        store.reserve_inventory(ORDER, lines(widget=5, gadget=4))
    assert available("widget") == 50
    assert available("gadget") == 3


def test_unknown_sku_counts_as_insufficient(tables, stock):
    with pytest.raises(InsufficientStock):
        store.reserve_inventory(ORDER, lines(ghost=1))


def test_release_gives_stock_back_and_is_idempotent(tables, stock):
    store.reserve_inventory(ORDER, lines(widget=5, gadget=2))
    assert store.release_inventory(ORDER) == "RELEASED"
    assert available("widget") == 50
    assert available("gadget") == 3
    assert store.release_inventory(ORDER) == "NOTHING_TO_RELEASE"
    assert available("widget") == 50


def test_release_without_a_reservation_does_nothing(tables, stock):
    assert store.release_inventory(ORDER) == "NOTHING_TO_RELEASE"
    assert available("widget") == 50


def test_reserve_after_release_works_again(tables, stock):
    store.reserve_inventory(ORDER, lines(widget=5))
    store.release_inventory(ORDER)
    assert store.reserve_inventory(ORDER, lines(widget=5)) == "RESERVED"
    assert available("widget") == 45
