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

The middleware proves the tax follows from the ``tax_rate`` the checkout
carries; only the merchant knows the rate is the right one. So the handlers
also refuse a checkout whose ``tax_rate`` is not the merchant's own
(``MERCHANT_TAX_RATE``): a caller cannot send 0% and a tax of 0.
"""

import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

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


# The merchant's tax rate, from the merchant's own system, never from the caller.
MERCHANT_TAX_RATE = Decimal("0.0825")


# Models: the UCP checkout fields this example reads. Amounts are integer
# minor units. Every model keeps the fields it does not name (extra="allow"),
# so the stored checkout is the one the middleware verified: a line's
# quantity_unit, discounts, an order.
class UcpModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class Ucp(UcpModel):
    version: str


class Item(UcpModel):
    id: str
    title: str
    price: int


class LineItem(UcpModel):
    id: str
    item: Item
    quantity: int = 1


class Total(UcpModel):
    type: str  # subtotal, tax, discount (negative), fulfillment, fee, total
    amount: int


class CheckoutRequest(UcpModel):
    ucp: Ucp
    currency: str = "USD"
    status: str = "incomplete"
    # The basis the tax is checked against, as a fraction (text or a JSON number).
    tax_rate: str | float | None = None
    line_items: list[LineItem]
    totals: list[Total]


class CheckoutResponse(CheckoutRequest):
    id: str


# Simple in-memory store
checkouts: dict[str, CheckoutResponse] = {}


def checkout_fields(request: CheckoutRequest) -> dict:
    """The checkout as sent, without an id: the server assigns the session id,
    so a checkout read back and sent again updates the session in the path.
    Only the fields the caller sent, an explicit null included: the stored
    and returned checkout is the one the middleware verified."""
    return request.model_dump(exclude={"id"}, exclude_unset=True)


def has_merchant_rate(request: CheckoutRequest) -> bool:
    """Whether the checkout's tax_rate is the merchant's own."""
    try:
        rate = Decimal(str(request.tax_rate)) if request.tax_rate is not None else None
    except InvalidOperation:
        return False
    return rate == MERCHANT_TAX_RATE


WRONG_RATE = f"tax_rate must be the merchant's rate {MERCHANT_TAX_RATE}"
NOT_FOUND = "Checkout not found"

# The error responses, for the OpenAPI schema. A 422 is one of three bodies:
# the middleware's VERIFICATION_FAILED (before any handler runs), FastAPI's
# request validation errors, or the handler's wrong tax rate.
REFUSED = f"The checkout does not verify (from the middleware), is not a valid request, or {WRONG_RATE}"


class VerificationFailed(UcpModel):
    """The middleware's 422: a checkout that does not verify."""

    error: str
    message: str
    code: str  # VERIFICATION_FAILED


class ErrorDetail(BaseModel):
    """FastAPI's error body: a message, or the request validation errors."""

    detail: str | list[dict[str, Any]]


@app.post("/checkout-sessions", response_model=CheckoutResponse, response_model_exclude_unset=True,
          status_code=201, responses={422: {"description": REFUSED, "model": VerificationFailed | ErrorDetail}})
async def create_checkout(request: CheckoutRequest):
    """
    Create a new checkout session.

    The middleware has already verified the checkout the agent sent:
    - Line items: price × quantity per line, adding up to the subtotal
    - Tax: tax_rate × the subtotal, rounded once
    - Totals: every entry other than total adds up to total

    A checkout that fails gets a 422 with details and never reaches here.
    The handler then checks what only the merchant knows: the tax rate.
    """
    if not has_merchant_rate(request):
        raise HTTPException(422, WRONG_RATE)
    checkout = CheckoutResponse(id=str(uuid.uuid4()), **checkout_fields(request))
    checkouts[checkout.id] = checkout
    return checkout


@app.get("/checkout-sessions/{checkout_id}", response_model=CheckoutResponse, response_model_exclude_unset=True,
         responses={404: {"description": NOT_FOUND, "model": ErrorDetail}})
async def get_checkout(checkout_id: str):
    """Get checkout session by ID."""
    if checkout_id not in checkouts:
        raise HTTPException(404, NOT_FOUND)
    return checkouts[checkout_id]


@app.put("/checkout-sessions/{checkout_id}", response_model=CheckoutResponse, response_model_exclude_unset=True,
         responses={404: {"description": NOT_FOUND, "model": ErrorDetail},
                    422: {"description": REFUSED, "model": VerificationFailed | ErrorDetail}})
async def update_checkout(checkout_id: str, request: CheckoutRequest):
    """
    Update checkout session.

    As on create: the middleware verified the updated checkout first.
    """
    if checkout_id not in checkouts:
        raise HTTPException(404, NOT_FOUND)
    if not has_merchant_rate(request):
        raise HTTPException(422, WRONG_RATE)
    checkout = CheckoutResponse(id=checkout_id, **checkout_fields(request))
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
