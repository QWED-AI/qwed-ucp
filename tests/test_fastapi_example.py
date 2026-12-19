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
    checkout_id = client.post("/checkout-sessions", json=CHECKOUT).json()["id"]
    assert client.put(f"/checkout-sessions/{checkout_id}", json=checkout).status_code == 422
    assert client.get(f"/checkout-sessions/{checkout_id}").json()["totals"] == CHECKOUT["totals"]
