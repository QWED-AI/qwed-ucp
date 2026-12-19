"""Example: FastAPI UCP Server with QWED-UCP Middleware

This demonstrates how to add QWED-UCP verification to a UCP merchant server.

A request is a UCP checkout, as UCP 2026-08-25 defines it: amounts are
integers in the currency's minor units (10000 is 100.00 USD), and the checkout
declares its ``ucp.version``. The middleware verifies the body before the
handler runs: the line items add up to the subtotal, the tax follows from
``tax_rate`` and the totals add up to the total. A checkout that does not
verify gets a 422 and never reaches a handler.

Try it:

    curl -X POST http://localhost:8182/checkout-sessions \\
      -H 'Content-Type: application/json' \\
      -d '{"ucp": {"version": "2026-08-25"}, "currency": "USD", "status": "incomplete",
           "tax_rate": "0.0825",
           "line_items": [{"id": "li_1", "quantity": 2,
                           "item": {"id": "roses", "title": "Roses", "price": 5000}}],
           "totals": [{"type": "subtotal", "amount": 10000}, {"type": "tax", "amount": 825},
                      {"type": "total", "amount": 10825}]}'

The same request with a tax of 800 gets a 422.
"""

import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

# Import QWED-UCP middleware
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware

app = FastAPI(
    title="QWED-UCP Demo Merchant",
    description="UCP Merchant with QWED verification",
    version="1.0.0"
)

# Add QWED-UCP middleware - verifies every POST, PUT and PATCH to these paths.
# Amounts are read as UCP minor units (the default since 0.7.0).
app.add_middleware(
    QWEDUCPMiddleware,
    verify_paths=["/checkout-sessions", "/checkout"],
    block_on_failure=True,  # Return 422 if verification fails
    include_details=True,   # Include guard details in error response
)


# Models: the UCP checkout fields this example uses. Amounts are integer
# minor units.
class Ucp(BaseModel):
    version: str


class Item(BaseModel):
    id: str
    title: str
    price: int


class LineItem(BaseModel):
    id: str
    item: Item
    quantity: int = 1


class Total(BaseModel):
    type: str  # subtotal, tax, discount (negative), fulfillment, fee, total
    amount: int


class CheckoutRequest(BaseModel):
    ucp: Ucp
    currency: str = "USD"
    status: str = "incomplete"
    # The integrator's tax rate, as a fraction: the basis the tax is checked against.
    tax_rate: str | None = None
    line_items: list[LineItem]
    totals: list[Total]


class CheckoutResponse(CheckoutRequest):
    id: str


# Simple in-memory store
checkouts: dict[str, CheckoutResponse] = {}


@app.post("/checkout-sessions", response_model=CheckoutResponse, response_model_exclude_none=True,
          status_code=201)
async def create_checkout(request: CheckoutRequest):
    """
    Create a new checkout session.

    The middleware has already verified the checkout the agent sent:
    - Line items: price × quantity per line, adding up to the subtotal
    - Tax: tax_rate × the subtotal, rounded once
    - Totals: every entry other than total adds up to total

    A checkout that fails gets a 422 with details and never reaches here.
    """
    checkout = CheckoutResponse(id=str(uuid.uuid4()), **request.model_dump())
    checkouts[checkout.id] = checkout
    return checkout


@app.get("/checkout-sessions/{checkout_id}", response_model=CheckoutResponse, response_model_exclude_none=True)
async def get_checkout(checkout_id: str):
    """Get checkout session by ID."""
    if checkout_id not in checkouts:
        raise HTTPException(404, "Checkout not found")
    return checkouts[checkout_id]


@app.put("/checkout-sessions/{checkout_id}", response_model=CheckoutResponse, response_model_exclude_none=True)
async def update_checkout(checkout_id: str, request: CheckoutRequest):
    """
    Update checkout session.

    As on create: the middleware verified the updated checkout first.
    """
    if checkout_id not in checkouts:
        raise HTTPException(404, "Checkout not found")
    checkout = CheckoutResponse(id=checkout_id, **request.model_dump())
    checkouts[checkout_id] = checkout
    return checkout


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "qwed_ucp": "enabled"}


if __name__ == "__main__":
    import uvicorn
    print("Starting QWED-UCP Demo Merchant on http://localhost:8182")
    print("QWED-UCP verification is ENABLED for /checkout-sessions")
    uvicorn.run(app, host="127.0.0.1", port=8182)
