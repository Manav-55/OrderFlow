import base64
import json

import pytest

from orderflow.common import store
from orderflow.handlers import orders_api
from tests.helpers import api_event, body_of

KEY = "idem-key-0001"


@pytest.fixture(autouse=True)
def fresh_idempotency():
    # The persistence layer holds a boto3 client: rebuild it inside each test's mocked AWS
    orders_api._idempotent_place_order.cache_clear()
    yield
    orders_api._idempotent_place_order.cache_clear()


def place(ctx, items, user="user-1", key=KEY, extra=None):
    body = {"items": items, **(extra or {})}
    event = api_event("POST", "/orders", body=body, headers={"idempotency-key": key}, user=user)
    return orders_api.handler(event, ctx)


def test_health_reports_ok(lambda_context):
    response = orders_api.handler(api_event("GET", "/health"), lambda_context)
    assert response["statusCode"] == 200
    assert body_of(response)["status"] == "ok"


def test_products_lists_the_catalog_with_stock(tables, stock, lambda_context):
    response = orders_api.handler(api_event("GET", "/products"), lambda_context)
    products = {p["sku"]: p for p in body_of(response)["products"]}
    assert response["statusCode"] == 200
    assert set(products) == {"widget", "gadget", "yacht"}
    assert products["gadget"] == {"sku": "gadget", "name": "Gadget", "price": 2500, "available": 3}


def test_order_total_comes_from_server_side_prices(tables, stock, lambda_context):
    response = place(
        lambda_context,
        [{"sku": "widget", "qty": 2}, {"sku": "gadget", "qty": 1}],
        extra={"total": 1, "unitPrice": 1},  # a client trying to set its own price is ignored
    )
    order = body_of(response)
    assert response["statusCode"] == 201
    assert order["status"] == "PENDING"
    assert order["total"] == 2 * 1000 + 2500
    assert {line["sku"]: line["unitPrice"] for line in order["items"]} == {"widget": 1000, "gadget": 2500}
    assert "paymentToken" not in order


def test_duplicate_skus_are_merged(tables, stock, lambda_context):
    order = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}, {"sku": "widget", "qty": 2}]))
    assert order["items"] == [{"sku": "widget", "qty": 3, "unitPrice": 1000}]


def test_same_idempotency_key_returns_the_same_order(tables, stock, lambda_context):
    first = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}]))
    second = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}]))
    assert first["orderId"] == second["orderId"]
    orders, _ = store.list_orders("user-1")
    assert len(orders) == 1


def test_idempotency_keys_are_scoped_per_user(tables, stock, lambda_context):
    one = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}], user="user-1"))
    two = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}], user="user-2"))
    assert one["orderId"] != two["orderId"]


def test_missing_idempotency_key_is_rejected(tables, stock, lambda_context):
    event = api_event("POST", "/orders", body={"items": [{"sku": "widget", "qty": 1}]})
    assert orders_api.handler(event, lambda_context)["statusCode"] == 400


@pytest.mark.parametrize(
    "items",
    [
        [],
        "not-a-list",
        [{"sku": "widget", "qty": 0}],
        [{"sku": "widget", "qty": True}],
        [{"sku": "widget", "qty": 1.5}],
        [{"sku": "bad sku!", "qty": 1}],
        [{"sku": "widget", "qty": 100}],
        [{"sku": f"s{n}", "qty": 1} for n in range(11)],
        ["widget"],
    ],
)
def test_invalid_items_are_rejected(tables, stock, lambda_context, items):
    assert place(lambda_context, items)["statusCode"] == 400


def test_unknown_sku_is_rejected(tables, stock, lambda_context):
    response = place(lambda_context, [{"sku": "does-not-exist", "qty": 1}])
    assert response["statusCode"] == 400
    assert "does-not-exist" in response["body"]


def test_non_json_body_is_rejected(tables, stock, lambda_context):
    event = api_event("POST", "/orders", headers={"idempotency-key": KEY})
    event["body"] = "{not json"
    assert orders_api.handler(event, lambda_context)["statusCode"] == 400


def test_owner_can_read_an_order_but_others_get_404(tables, stock, lambda_context):
    order = body_of(place(lambda_context, [{"sku": "widget", "qty": 1}], user="user-1"))
    path = f"/orders/{order['orderId']}"

    mine = orders_api.handler(api_event("GET", path, user="user-1"), lambda_context)
    theirs = orders_api.handler(api_event("GET", path, user="user-2"), lambda_context)
    missing = orders_api.handler(api_event("GET", "/orders/nope", user="user-1"), lambda_context)

    assert mine["statusCode"] == 200
    assert theirs["statusCode"] == 404
    assert missing["statusCode"] == 404


def test_listing_returns_only_my_orders_and_paginates(tables, stock, lambda_context):
    for number in range(3):
        place(lambda_context, [{"sku": "widget", "qty": 1}], key=f"mine-key-{number:04d}")
    place(lambda_context, [{"sku": "widget", "qty": 1}], user="user-2", key="other-key-0001")

    page1 = body_of(
        orders_api.handler(api_event("GET", "/orders", query={"limit": "2"}), lambda_context)
    )
    assert len(page1["orders"]) == 2
    assert "nextToken" in page1

    page2 = body_of(
        orders_api.handler(
            api_event("GET", "/orders", query={"limit": "2", "nextToken": page1["nextToken"]}),
            lambda_context,
        )
    )
    ids = [o["orderId"] for o in page1["orders"] + page2["orders"]]
    assert len(ids) == 3 and len(set(ids)) == 3


def test_a_tampered_page_token_cannot_read_another_users_orders(tables, stock, lambda_context):
    place(lambda_context, [{"sku": "widget", "qty": 1}], user="user-2", key="other-key-0001")
    forged = base64.urlsafe_b64encode(
        json.dumps({"GSI1PK": "USER#user-2", "GSI1SK": "ORDER#x", "PK": "ORDER#x", "SK": "META"}).encode()
    ).decode()
    response = orders_api.handler(
        api_event("GET", "/orders", query={"nextToken": forged}, user="user-1"), lambda_context
    )
    assert response["statusCode"] == 400


@pytest.mark.parametrize("limit", ["0", "101", "abc"])
def test_bad_limit_is_rejected(tables, lambda_context, limit):
    response = orders_api.handler(api_event("GET", "/orders", query={"limit": limit}), lambda_context)
    assert response["statusCode"] == 400
