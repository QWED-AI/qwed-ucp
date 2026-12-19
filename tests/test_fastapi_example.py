"""examples/fastapi_server.py works with the middleware it sets up (#88).

The example is run as written, so it cannot drift from the middleware again:
a checkout built from its own request model is accepted, and one the
middleware refuses never reaches a handler.
"""

import copy
import importlib.util
from pathlib import Path

import pytest
from starlette.testclient import TestClient

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "fastapi_server.py"

# The checkout in the example's docstring: 2 x 5000, tax 8.25%.
CHECKOUT = {
    "ucp": {"version": "2026-08-25"},
    "currency": "USD",
    "status": "incomplete",
    "tax_rate": "0.0825",
    "line_items": [{"id": "li_1", "quantity": 2, "item": {"id": "roses", "title": "Roses", "price": 5000}}],
    "totals": [
        {"type": "subtotal", "amount": 10000},
        {"type": "tax", "amount": 825},
        {"type": "total", "amount": 10825},
    ],
}


@pytest.fixture
def client():
    spec = importlib.util.spec_from_file_location("fastapi_server_example", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return TestClient(module.app)


def _with(**changes):
    checkout = copy.deepcopy(CHECKOUT)
    checkout.update(changes)
    return checkout


def test_a_verified_checkout_is_created_and_read_back(client):
    created = client.post("/checkout-sessions", json=CHECKOUT)
    assert created.status_code == 201, created.text
    body = created.json()
    assert {k: v for k, v in body.items() if k != "id"} == CHECKOUT
    assert client.get(f"/checkout-sessions/{body['id']}").json() == body


def test_a_verified_update_is_stored(client):
    checkout_id = client.post("/checkout-sessions", json=CHECKOUT).json()["id"]
    line = {"id": "li_1", "quantity": 3, "item": {"id": "roses", "title": "Roses", "price": 5000}}
    totals = [{"type": "subtotal", "amount": 15000}, {"type": "tax", "amount": 1238},
              {"type": "total", "amount": 16238}]
    updated = client.put(f"/checkout-sessions/{checkout_id}", json=_with(line_items=[line], totals=totals))
    assert updated.status_code == 200, updated.text
    assert updated.json()["totals"] == totals


@pytest.mark.parametrize("checkout", [
    # 800 is not 8.25% of 10000.
    _with(totals=[{"type": "subtotal", "amount": 10000}, {"type": "tax", "amount": 800},
                  {"type": "total", "amount": 10800}]),
    # The lines add up to 10000, not 12000.
    _with(totals=[{"type": "subtotal", "amount": 12000}, {"type": "tax", "amount": 990},
                  {"type": "total", "amount": 12990}]),
    # Decimal amounts, as the example wrote them before.
    _with(totals=[{"type": "subtotal", "amount": 100.0}, {"type": "tax", "amount": 8.25},
                  {"type": "total", "amount": 108.25}]),
    {k: v for k, v in CHECKOUT.items() if k != "ucp"},
    {k: v for k, v in CHECKOUT.items() if k != "line_items"},
], ids=["wrong-tax", "wrong-subtotal", "decimal-amounts", "no-ucp-version", "no-line-items"])
def test_a_checkout_that_does_not_verify_never_reaches_a_handler(client, checkout):
    refused = client.post("/checkout-sessions", json=checkout)
    assert refused.status_code == 422
    assert refused.json()["code"] == "VERIFICATION_FAILED"
    _assert_a_refused_update_changes_nothing(client, checkout)


def _assert_a_refused_update_changes_nothing(client, checkout):
    stored = client.post("/checkout-sessions", json=CHECKOUT).json()
    assert client.put(f"/checkout-sessions/{stored['id']}", json=checkout).status_code == 422
    assert client.get(f"/checkout-sessions/{stored['id']}").json() == stored


@pytest.mark.parametrize("rate,tax", [("0", 0), ("0.05", 500), (None, 0)], ids=["zero", "lower", "none"])
def test_a_rate_that_is_not_the_merchants_is_refused(client, rate, tax):
    """The middleware proves tax = rate x base; only the merchant can say the rate is right."""
    totals = [{"type": "subtotal", "amount": 10000}, *([{"type": "tax", "amount": tax}] if tax else []),
              {"type": "total", "amount": 10000 + tax}]
    checkout = _with(totals=totals, tax_rate=rate)
    if rate is None:
        del checkout["tax_rate"]
    refused = client.post("/checkout-sessions", json=checkout)
    assert refused.status_code == 422
    assert "merchant's rate" in refused.json()["detail"]
    _assert_a_refused_update_changes_nothing(client, checkout)


def test_a_checkout_read_back_can_be_sent_again(client):
    """A caller's id never replaces the session id: on create the server assigns
    one, on update the path names it."""
    first = client.post("/checkout-sessions", json=_with(id="chosen-by-caller"))
    assert first.status_code == 201, first.text
    stored = first.json()
    assert stored["id"] != "chosen-by-caller"
    again = client.put(f"/checkout-sessions/{stored['id']}", json=stored)
    assert again.status_code == 200, again.text
    assert again.json() == stored
    other = client.post("/checkout-sessions", json=CHECKOUT).json()["id"]
    moved = client.put(f"/checkout-sessions/{other}", json=stored)
    assert moved.status_code == 200, moved.text
    assert moved.json()["id"] == other
    assert client.get(f"/checkout-sessions/{stored['id']}").json() == stored


def _schema_refs(response):
    schema = response["content"]["application/json"]["schema"]
    return {ref["$ref"].rsplit("/", 1)[1] for ref in schema.get("anyOf", [schema])}


def test_every_error_a_handler_raises_is_in_the_openapi_schema(client):
    """Each documented error names the bodies it can carry, and the 422 keeps
    FastAPI's request validation errors beside the middleware's refusal."""
    paths = client.get("/openapi.json").json()["paths"]
    item = "/checkout-sessions/{checkout_id}"
    for responses in (paths["/checkout-sessions"]["post"]["responses"], paths[item]["put"]["responses"]):
        assert _schema_refs(responses["422"]) == {"VerificationFailed", "ErrorDetail"}
    for responses in (paths[item]["get"]["responses"], paths[item]["put"]["responses"]):
        assert _schema_refs(responses["404"]) == {"ErrorDetail"}

    missing = client.get("/checkout-sessions/missing")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Checkout not found"}
    assert client.put("/checkout-sessions/missing", json=CHECKOUT).status_code == 404
    # A request FastAPI cannot read (the middleware verifies it first; the model refuses it).
    invalid = client.post("/checkout-sessions", json=_with(line_items=[{"id": "li_1", "quantity": 2,
                                                                         "item": {"id": "x", "price": 5000}}]))
    assert invalid.status_code == 422
    assert isinstance(invalid.json()["detail"], list)


def test_an_explicit_null_survives_a_round_trip(client):
    """The response is the checkout as sent: a null the caller wrote is kept, so
    the body read back and sent again stores the same checkout."""
    checkout = _with(line_items=[{"id": "li_1", "quantity": 2,
                                  "item": {"id": "roses", "title": "Roses", "price": 5000, "quantity_unit": None}}])
    created = client.post("/checkout-sessions", json=checkout)
    assert created.status_code == 201, created.text
    stored = created.json()
    assert stored["line_items"][0]["item"]["quantity_unit"] is None
    assert client.get(f"/checkout-sessions/{stored['id']}").json() == stored
    assert client.put(f"/checkout-sessions/{stored['id']}", json=stored).json() == stored


def test_the_rate_may_be_a_json_number(client):
    created = client.post("/checkout-sessions", json=_with(tax_rate=0.0825))
    assert created.status_code == 201, created.text


def test_the_stored_checkout_keeps_every_field_the_middleware_verified(client):
    """quantity_unit changes the line's amount, so dropping it would store a different checkout."""
    line = {"id": "li_1", "quantity": 125,
            "item": {"id": "fasteners", "title": "Fasteners", "price": 1299,
                     "quantity_unit": {"unit": "KGM", "scale": 2, "display_text": "kg"}}}
    totals = [{"type": "subtotal", "amount": 1624}, {"type": "tax", "amount": 134},
              {"type": "total", "amount": 1758}]
    checkout = _with(line_items=[line], totals=totals, messages=[{"type": "info", "content": "converted"}])
    created = client.post("/checkout-sessions", json=checkout)
    assert created.status_code == 201, created.text
    assert {k: v for k, v in created.json().items() if k != "id"} == checkout
