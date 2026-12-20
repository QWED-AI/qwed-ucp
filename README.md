<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/qwed-lockup-white.svg">
    <img src="assets/qwed-lockup.svg" alt="QWED" height="56">
  </picture>
  <h1>QWED-UCP</h1>
  <h3>Deterministic Verification Middleware for Universal Commerce Protocol</h3>

  > **Verify AI agent commerce before the money moves.**

  <p>
    QWED-UCP sits between AI agents and payment processors — catching miscalculated totals,<br>
    invalid state transitions, and malformed checkouts <b>before</b> they hit production.
  </p>

  [![PyPI](https://img.shields.io/pypi/v/qwed-ucp?color=blue&label=PyPI)](https://pypi.org/project/qwed-ucp/)
  [![CI](https://github.com/QWED-AI/qwed-ucp/actions/workflows/ci.yml/badge.svg)](https://github.com/QWED-AI/qwed-ucp/actions)
  [![License](https://img.shields.io/badge/License-Apache%202.0-green.svg)](LICENSE)
  [![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://python.org)
  [![Verified by QWED](https://img.shields.io/badge/Verified_by-QWED-00C853?style=flat&logo=checkmarx)](https://github.com/QWED-AI/qwed-ucp)
  [![Snyk](https://snyk.io/test/github/QWED-AI/qwed-ucp/badge.svg)](https://snyk.io/test/github/QWED-AI/qwed-ucp)
  [![GitHub stars](https://img.shields.io/github/stars/QWED-AI/qwed-ucp?style=social)](https://github.com/QWED-AI/qwed-ucp)

  <a href="#-quick-start">Quick Start</a> ·
  <a href="#-the-guards">The Guards</a> ·
  <a href="#-integration">Integration</a> ·
  <a href="#-trust-status">Trust Status</a> ·
  <a href="https://docs.qwedai.tech/docs/ucp/overview">📖 Docs</a>
</div>

---

## 🚨 The Problem

AI agents (Gemini, ChatGPT, Claude) now generate e-commerce checkouts directly —
cart totals, tax, discounts, refunds, fees. These agents hallucinate on math:

| Scenario | LLM Output | Correct | Caught when the checkout carries |
|----------|------------|---------|----------------------------------|
| 8.25% tax on $100 | "$8.00 tax" | $8.25 | `"tax_rate": 0.0825` |
| 10% off $99.99 | "$9.00 discount" | $10.00 | `"discount_rate": 0.10` |
| $50 + $30 + $20 cart | "$110.00 subtotal" | $100.00 | `line_items` with prices |
| 8.25% tax after $10 off $100 | tax on $100 ($8.25) | tax on $90 ($7.43) | `"tax_basis": "subtotal_after_discount"` |

QWED-UCP blocks these errors **before they reach a payment processor**. It
works every amount out again from its basis: a tax, discount, fee or shipping
amount with no basis it can check is `UNVERIFIABLE`, never `VERIFIED`. See
[What each amount is checked against](#what-each-amount-is-checked-against).

---

## ✅ What QWED-UCP Is (and Isn't)

### QWED-UCP IS:
- **Verification middleware** that checks AI-generated UCP checkouts
- **Deterministic** — uses Decimal math (no floating-point errors) and state-machine logic
- **Open source** (Apache 2.0) — integrate into any e-commerce workflow
- **A safety layer** — catches calculation errors and invalid state transitions before payment

### QWED-UCP is NOT:
- ~~A shopping cart~~ — use Shopify, WooCommerce, or Stripe for that
- ~~A payment processor~~ — use Stripe, Adyen, or Square for that
- ~~A fraud detection system~~ — use Sift, Signifyd, or Riskified for that
- ~~A replacement for e-commerce platforms~~ — we just verify the math

> **Think of QWED-UCP as the "accountant" that reviews every AI checkout before payment.**
>
> Shopify builds carts. Stripe processes payments. **QWED verifies the math.**

---

## 🆚 How QWED-UCP Differs from E-Commerce Platforms

| Aspect | Shopify / Stripe / Adyen | QWED-UCP |
|--------|--------------------------|----------|
| **Purpose** | Build carts, process payments | Verify calculations |
| **Approach** | Trust AI outputs | Deterministically verify AI outputs |
| **Accuracy** | ~99% (edge cases fail) | 100% deterministic |
| **Tech** | Standard floating-point | Decimal + JSON Schema |
| **Integration** | Replace your stack | Sits between AI and payment |
| **Pricing** | Transaction fees | Free (Apache 2.0) |

### Use Together

```
┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│   AI Agent   │ ──► │  QWED-UCP    │ ──► │    Stripe    │
│ (checkout)   │     │  (verifies)  │     │  (payment)   │
└──────────────┘     └──────────────┘     └──────────────┘
```

---

## 🛡️ The Guards

QWED-UCP ships **10 verification guards**. `UCPVerifier.verify_checkout()` runs
the 4 **core guards** as a fail-closed pipeline; the remaining 6 guards are
available as standalone classes for manual or middleware use.

### Core Guards (run by `verify_checkout()`)

| Guard | Engine | What It Verifies |
|-------|--------|------------------|
| **Money Guard** | Decimal / integers | UCP's totals rules (signs, one subtotal and one total, every entry adds up to the total), with each discount and charge worked out again from its basis |
| **State Guard** | Manual state logic | The UCP checkout statuses and what each needs: `requires_escalation` a non-empty `continue_url`; `ready_for_complete`, `complete_in_progress` and `completed` non-empty `line_items`; `completed` an `order`; `complete_in_progress` no `order` at all |
| **Structure Guard** | JSON Schema | The money fields of the UCP checkout schema (amounts are integers, the status is a UCP status, `line_items` is present) |
| **Line Items Guard** | Decimal / integers | price × quantity × 10^-scale per line, each line's own totals, and the line items add up to the subtotal |

### Standalone Guards

| Guard | Engine | What It Verifies |
|-------|--------|------------------|
| **Discount Guard** | Decimal | Percentage and fixed discount calculations |
| **Currency Guard** | Decimal | ISO 4217 codes and minor units (JPY 0, USD 2, KWD 3), conversions |
| **Refund Guard** | Decimal | Full/partial refund amounts, tax reversals |
| **Tip Guard** | Decimal | Pre/post-tax tip calculations, min/max bounds |
| **Fee Guard** | Decimal | Service fees, delivery fees, platform fees |
| **Attestation Guard** | JWT (PyJWT) | Context-bound attestation tokens with in-memory replay protection |

---

## 🚀 Quick Start

### Installation

```bash
pip install qwed-ucp
```

### Verify a Checkout

```python
from qwed_ucp import UCPVerifier

verifier = UCPVerifier()  # UCP 2026-08-25: amounts in minor units

checkout = {
    "ucp": {"version": "2026-08-25"},
    "id": "chk_1",
    "status": "ready_for_complete",
    "currency": "USD",
    "line_items": [
        {"id": "li_1", "item": {"id": "item_123", "title": "Red T-Shirt", "price": 2500}, "quantity": 2}
    ],
    "totals": [
        {"type": "subtotal", "amount": 5000},   # $50.00
        {"type": "tax", "amount": 400},         # $4.00
        {"type": "total", "amount": 5400}
    ],
    "tax_rate": 0.08,   # from your tax system, not from the agent
}

result = verifier.verify_checkout(checkout)

if result.verified:
    print("✅ Transaction verified — safe to process!")
else:
    print(f"❌ Verification failed: {result.error}")
```

`verify_checkout()` is always a **full fail-closed trust verdict**: it returns
`verified=True` only when Money Guard, State Guard, Structure Guard and Line
Items Guard all pass. With a tax of `401` the same checkout is `FAILED` (8% of
5000 is 400); without `tax_rate` it is `UNVERIFIABLE`.

### Amounts, spec version and rounding (v0.7.0)

Since 0.7.0 QWED-UCP reads a checkout as the
[UCP checkout specification](https://ucp.dev/latest/specification/shopping/checkout/)
(2026-08-25) defines it. Every amount is a **signed integer in the
currency's minor units**: `5000` is $50.00, `1235` is 1.235 KWD, `1000` is
¥1000. No version of the specification has used decimal major units.

How amounts are read comes from your configuration, never from the checkout:

| Option | Python | Express | GitHub Action | Values | Default |
|---|---|---|---|---|---|
| Amount format | `amount_format` | `amountFormat` | `amount-format` | `"minor"`, `"decimal"` | `"minor"` |
| UCP version | `spec_version` | `specVersion` | `spec-version` | `"2026-08-25"`, `"2026-04-08"` | `"2026-08-25"` |
| Rounding | `rounding_mode` | `roundingMode` | `rounding-mode` | `"half_up"`, `"half_even"`, `"down"`, `"up"` | `"half_up"` |

```python
UCPVerifier(rounding_mode="half_even")   # your business rounds half to even
UCPVerifier(amount_format="decimal")     # the format before 0.7.0 (deprecated)
```

- **The format is never guessed.** An unknown option value raises
  `ValueError` (`TypeError` in Express). `"decimal"` reads amounts as before
  0.7.0 (decimal major units, every amount positive); a checkout that declares
  a `ucp.version` is `UNVERIFIABLE` in it, because its amounts are minor units.
  It is deprecated since 0.8.0 and is to be removed in 1.0.0: asking for it
  issues a `DeprecationWarning` at your own line in Python, and a one-time
  `DeprecationWarning` (`QWED_UCP_DECIMAL_FORMAT`) in Express. The verdicts
  do not change. `QWEDUCPMiddleware` is the exception to "your own line":
  Starlette builds it on the first request, after `add_middleware` has
  returned, so its warning names FastAPI's or Starlette's line.
- **Version.** A checkout's `ucp.version` must be the configured
  `spec_version`; another supported or an unknown version is `UNVERIFIABLE`,
  a malformed one `FAILED`. A checkout with no `ucp` or no `ucp.version`
  is `UNVERIFIABLE`: there is no version to read its amounts against.
  `null` counts as absent, for `ucp` and for `ucp.version`. 2026-01-11 and
  2026-01-23 (positive discounts) are not supported.
- **Line items.** UCP requires `line_items`. In the minor format a checkout
  without them (or with `null`) is `FAILED`, as an empty list is when the
  subtotal is not 0: the subtotal has no basis.
- **Amounts as parsed.** Amounts are checked after JSON parsing. A JSON
  number that a standard parser (Python's `json`, JavaScript's `JSON.parse`)
  reads as an integer, such as `100.0`, `1e2` or `100.0000000000000001`, is
  read as that integer. To refuse those spellings, check the raw JSON before
  it is parsed.
- **Rounding.** UCP leaves rounding to the business. A computed amount (rate ×
  base, a line's price × quantity) is rounded once, with your mode; there is
  no tolerance, and a claimed amount is never rounded.
- **Context.** Every result records the context it was read in
  (`amount_format`, `spec_version`, `rounding_mode` and the qwed-ucp
  version), and so does every attestation token. A full verifier result
  (`verify_checkout()`) has it as `result.context`; a single guard's result,
  and `verify_totals_only()`'s, as `result.details["context"]`.

The specification's totals rules (Checkout, "Total"), all enforced:

- Exactly one `subtotal` and one `total`; other types may repeat and are added
  up ("Repeating Types").
- Signs ("Well-Known Types"): `discount` and `items_discount` are negative;
  `subtotal`, `fulfillment`, `tax` and `fee` are not. A wrong sign is `FAILED`,
  never repaired. QWED-UCP also refuses a negative `total`.
- A business-defined type (`service_charge`, `store_credit`, ...) needs
  `display_text`; its sign is its direction. QWED-UCP has no basis to check it
  against, so it is `UNVERIFIABLE`. Types are compared exactly: `"Discount"`
  or `"discount "` is a business-defined type, not a discount.
- An entry's `lines` add up to its amount ("Sub-Lines").
- Every entry other than `total` adds up to `total` ("Verification").
- A line is `price × quantity × 10^-scale` (`item.quantity_unit.scale`,
  from 2026-08-25; a 2026-04-08 checkout with a `quantity_unit` is
  `UNVERIFIABLE`, since that version has none), rounded once ("Pricing a
  line"); a line's own `totals` agree with it. In
  a line's `totals` only `subtotal`, `items_discount` and `total` can be
  checked; any other entry (a line tax, a business-defined line charge) is
  `UNVERIFIABLE`, and a business-defined one without `display_text` is
  `FAILED`. A line's `totals` are checked for shape, sign and sum even when
  the line has no price (the sum then starts from the stated subtotal).
- Every amount is an integer within ±(2^53 − 1) (Overview, "Integer range and
  ingestion"): `100.5`, `"100"`, `true`, NaN or a larger number is `FAILED`.
  `100.0` is read as 100.

### What each amount is checked against

Every non-zero component is worked out again from its basis. A component that
disagrees with its basis is `FAILED`; one with no basis the Money Guard can
check is `UNVERIFIABLE`. A basis given for a component is checked even when
the component is zero or missing, so a rate cannot be paired with an
under-claimed amount.

| Component | Basis | Checked as |
|-----------|-------|------------|
| `tax` | `tax_rate` | tax = rate × tax base |
| `tax` | `tax_lines` or `tax_breakdown`: `[{"rate", "amount"}, ...]` | each amount = its rate × tax base; amounts add up to the tax |
| tax base | `tax_basis`: `"subtotal"`, `"subtotal_after_discount"` or `"subtotal_after_discount_plus_fulfillment"` | names the amount tax is charged on; the amount itself comes from `totals`. Only these exact spellings are accepted. Without `tax_basis` the base is the subtotal, but only when discount, fulfillment and fee are all zero; otherwise the rates are `UNVERIFIABLE`, and the tax lines' shapes, signs and sum are still checked |
| `discount` | `discount_rate` | discount = rate × subtotal |
| `discount`, `items_discount` | `discounts.applied`: `[{"amount", "allocations"}, ...]` (Discount extension) | amounts are positive; an entry whose allocations all select line items (all of them: `$.line_items`, `$['line_items'][*]`; or one by its index: `$.line_items[0]`, `$['line_items'][0]`) counts towards `items_discount`, one whose allocations select other members (`$.totals[...]`) towards `discount`; an entry allocated to both, or to a path of another shape (a wildcard, a union or descendants first; a filter, a slice or a negative index on `line_items`; a path into a line such as `$.line_items[0].item`, which qwed-ucp does not resolve against the line), is `UNVERIFIABLE`; a path that does not start with `$`, or that selects no line (an index past the last line), is `FAILED`; allocations add up to their entry; each side adds up to its total |
| `items_discount` | the line items' own `items_discount` entries | when every line has `totals`, they add up to the checkout's `items_discount` (a line without one adds 0); when some line has none, those that are given may not exceed it |
| `fee` | `fees`: `[{"amount"}, ...]` or one `{"amount"}` | amounts add up to the fee |
| `fulfillment` | `shipping`: `[{"amount"}, ...]` or one `{"amount"}` | amounts add up to the fulfillment amount |
| `subtotal` | `line_items` | price × quantity per line, lines add up to the subtotal |

- Rates are fractions from 0 to 1: `0.0825` is 8.25%, `0.10` is 10%. `10`,
  `"8.25%"`, `"yes"`, a negative rate or a rate over 1 is `UNVERIFIABLE`.
- Computed amounts are rounded once with the configured rounding mode (half
  up by default) to a whole minor unit; in the decimal format, to the
  currency's minor units (USD 2, JPY 0, KWD 3).
- Discounts may never exceed the subtotal. In the decimal format no amount
  may be negative.
- The specification has no tax rate, discount rate or tax basis. `tax_rate`,
  `tax_lines`, `tax_basis`, `discount_rate`, `shipping` and `fees` must come
  from your own systems (your tax engine, your promotions, your carrier
  rates), never from the agent whose checkout is being checked.
- Fields that describe a component without an amount (`discount_code`,
  `fee_type`, `shipping_address`, `fulfillment_method`, `delivery`,
  `tax_details` and the like) prove nothing on their own.
- Itemised lists (`fees`, `shipping`, `discounts.applied`) prove that the
  component adds up, not that each listed amount is the right price, in the
  same way `line_items` proves the subtotal from the prices it is given.

### Verify Totals Only

```python
# Math-only check — does not verify state or schema
result = verifier.verify_totals_only(checkout)
```

> ⚠️ Do not treat `verify_totals_only()` as a final transaction verdict.
> It only runs the Money Guard and does not check state or schema validity.

---

## 📊 Interpreting Results

### Shared Fields (all results)

| Field | Type | Description |
|-------|------|-------------|
| `verified` | `bool` | Convenience flag — `True` only when `status == TrustStatus.VERIFIED` |
| `status` | `TrustStatus` | Typed trust verdict — see [Trust Status](#-trust-status) |
| `error` | `Optional[str]` | Error message when verification fails |

### Top-Level Only (`UCPVerificationResult`)

| Field | Type | Description |
|-------|------|-------------|
| `engine` | `str` | `"QWED-Deterministic-v1"` (a fixed label; the [Verification Context](#verification-context-document) describes the verification) |
| `guards` | `list[GuardResult]` | Individual guard outcomes |
| `verification_mode` | `str` | `"deterministic"` (a fixed label, as `engine`) |
| `context` | `dict` | How the amounts were read: `amount_format`, `spec_version`, `rounding_mode`, `qwed_ucp_version` |
| `checkout_hash` | `Optional[str]` | `"sha256:"` and the SHA-256 of the checkout's canonical JSON (RFC 8785); `None` when the checkout has none (NaN, a lone surrogate, nesting deeper than 64, any number beyond ±2**53, which the guards may read two ways) |

### Branching on `status` (preferred)

```python
from qwed_ucp import UCPVerifier, TrustStatus

verifier = UCPVerifier()
result = verifier.verify_checkout(checkout)

if result.status == TrustStatus.VERIFIED:
    proceed_to_payment(checkout)
elif result.status == TrustStatus.ENGINE_ERROR:
    page_operator("Verifier crashed — manual review required")
else:
    reject_transaction(f"Proof failed: {result.status}")
```

### Aggregation

`verify_checkout()` propagates the most-severe guard status to the top level
(fail-closed ordering):

| Top-level status | Triggered when |
|---|---|
| `ENGINE_ERROR` | Any guard raised an exception |
| `QUARANTINED` | A guard returned `QUARANTINED` (reserved) |
| `FAILED` | A guard deterministically disproved the transaction |
| `UNVERIFIABLE` | Most-severe guard status is `UNVERIFIABLE` |
| `UNSUPPORTED` | Most-severe guard status is `UNSUPPORTED` |
| `PARTIAL` | Most-severe guard status is `PARTIAL` |
| `VERIFIED` | All guards passed |

### Verification Context document

`result.to_verification_context()` returns the result as a
[QWED Verification Context](https://github.com/QWED-AI/qwed-verification/tree/main/spec)
v1.0 document: the statement checked, how it is read (the UCP version and
amount format), the verifier (`qwed-ucp`, its version and configuration),
the evidence (the checkout's hash and each guard's status), its `proof_ref`
(SHA-256 of the canonical JSON of all of these) and the admission.

```python
document = verifier.verify_checkout(checkout).to_verification_context()
if document["context"]["decision"]["admission"] == "ADMIT":
    proceed_to_payment(checkout)
```

Gate on the admission, not on the verdict. The spec has no `FAILED`: a
checkout proven wrong is `VERIFIED` with admission `DENY`.

| `status` | `verdict` | `admission` |
|---|---|---|
| `VERIFIED` | `VERIFIED` | `ADMIT` |
| `FAILED` | `VERIFIED` | `DENY` |
| `UNVERIFIABLE`, `UNSUPPORTED`, `PARTIAL` | `UNVERIFIABLE` | `DENY` |
| `ENGINE_ERROR`, `QUARANTINED` | `BLOCKED` | `DENY` |

- The document is v1.0: it is not signed. Its `proof_ref` shows that the
  document is whole, not who wrote it. To trust a verdict another service
  reached, verify the checkout again or use an [attestation](#-attestationguard).
- No error text and no value of the checkout is copied in: the checkout is
  named by its hash.
- The document is built from these fields of the result: `status`,
  `verified`, each guard's name, status and `verified`, `context` and
  `checkout_hash`. Other fields, such as `error`, are not read. The builder
  checks only that the fields are well formed and agree with each other.
  It gives `BLOCKED` for an unknown status, guard list, context or
  qwed-ucp version, for a malformed or missing hash, and for a status that
  disagrees with the guards or with `verified`. A checkout with no
  canonical encoding also gives `BLOCKED`.
- It does not detect a change that stays consistent, such as another
  supported `context` or another well-formed `checkout_hash`, and it does
  not show who made the result: a result built by hand with consistent
  fields gives an `ADMIT` document. Build the document from the result
  `verify_checkout` returned, unchanged. To trust a verdict reached
  elsewhere, verify the checkout again or use an attestation, which
  verifies the checkout itself.
- The Express middleware's `toVerificationContext(result)` gives the same
  document, byte for byte once canonicalised, `proof_ref` included: both run
  the Money, State, Structure and Line Items Guard, in that order, with the
  same verdicts. [`tests/fixtures/verification_context_parity.json`](tests/fixtures/verification_context_parity.json)
  holds the cases and the documents both must write.
- The canonical encoding is tested against qwed-verification's shared
  vectors ([`tests/fixtures/qwed_verification`](tests/fixtures/qwed_verification)).

---

## 🔌 Integration

### FastAPI Middleware

QWED-UCP ships a configurable FastAPI/Starlette middleware (requires Starlette,
included with `pip install qwed-ucp`) that intercepts checkout requests and
verifies them automatically:

```python
from fastapi import FastAPI
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware

app = FastAPI()
app.add_middleware(QWEDUCPMiddleware)
```

The middleware:
- Intercepts `POST`/`PUT`/`PATCH` to any path containing `/checkout`, `/cart`
  or `/payment` (so `/checkout-sessions/123` and `/{tenant}/checkout` too).
  It reads the path the router dispatches on (`scope["path"]`), and compares
  without case, compatibility forms or zero-width characters: `/CHECKOUT`,
  `/tenantA%23/checkout` and a poisoned `Host` header are all verified. A
  fragment anywhere in the path matches, so it may also verify a path that is
  not a checkout (`/api/payment-reconciliation`); that request is checked, and
  blocked if its body is not a verifying checkout. Name narrower fragments in
  `verify_paths` if that is too wide.
- Returns `422 Unprocessable Entity` on verification failure
- Sets headers `X-QWED-Verified`, `X-QWED-Guards-Passed`, `X-QWED-Error`
- Runs core guards (Money, State, Schema, Line Items) plus optional advanced guards
- **Always fail-closed** on empty body, malformed JSON, or non-dict payload

Configuration:

```python
app.add_middleware(QWEDUCPMiddleware,
    block_on_failure=True,       # Block on verification failure (default)
    include_details=True,        # Include guard details in error response
    use_advanced_guards=True,    # Also run Discount and Currency guards (decimal format only)
    verify_paths=["/checkout"],  # Override default path list
    verify_methods=["POST"],     # Override default method list
    amount_format="minor",       # Default; "decimal" for the format before 0.7.0
    spec_version="2026-08-25",   # Default
    rounding_mode="half_up",     # Default
)
```

The Discount and Currency guards read decimal amounts, so they run only with
`amount_format="decimal"`; in the minor format the Money Guard checks the
discounts.

`block_on_failure=False` lets a checkout that fails verification reach your
handler. All that marks it is the `X-QWED-Verified: false` and `X-QWED-Error`
response headers and a warning in the `qwed_ucp.middleware` log. It must be asked for in so many words:

```python
app.add_middleware(QWEDUCPMiddleware, block_on_failure=False, acknowledge_fail_open=True)
```

Without `acknowledge_fail_open=True` the middleware refuses to start.

Starlette 1.0.1 or later is required (CVE-2026-48710: a `Host` header that
empties the rebuilt URL path). If you cannot upgrade yet, put
`TrustedHostMiddleware` in front of the app.

A helper dependency is also available for manual injection:

```python
from qwed_ucp.middleware.fastapi import create_verification_dependency

verify = create_verification_dependency()

@app.post("/checkout")
async def create_checkout(
    checkout: dict,
    verification = Depends(verify)
):
    if not verification["verified"]:
        raise HTTPException(422, verification["error"])
    ...
```

### Express.js Middleware

QWED-UCP also ships an Express.js middleware:

```javascript
const express = require('express');
const { createQWEDUCPMiddleware } = require('qwed-ucp');

const app = express();
app.use(express.json());
app.use(createQWEDUCPMiddleware());  // or { amountFormat, specVersion, roundingMode }

app.post('/checkout', (req, res) => {
    res.json({ status: 'verified', checkout: req.body });
});
```

See [`examples/express_server.js`](examples/express_server.js) for a complete
example with rate limiting and security hardening.

The Express Money and Line Items guards apply the same basis rules as the
Python guards, and reach the same verdict on every case in
[`tests/fixtures/basis_parity*.json`](tests/fixtures/). Each
guard result, and the result of `verifyCheckoutLocally()`, carries a `status`
of `VERIFIED`, `FAILED` or `UNVERIFIABLE`. `verifyCheckoutLocally(checkout,
options)` and the guards take the options as their second argument, and the
result carries the `context` and the `checkoutHash`. Minor-unit amounts are
worked with as `BigInt`s, never floats. `toVerificationContext(result)`
returns the [Verification Context document](#verification-context-document).

### Stripe

```python
import stripe
from qwed_ucp import UCPVerifier

def create_payment_intent(ucp_checkout):
    verifier = UCPVerifier()
    result = verifier.verify_checkout(ucp_checkout)

    if not result.verified:
        raise ValueError(f"Checkout math error: {result.error}")

    total = next(
        (item["amount"] for item in ucp_checkout["totals"]
         if item["type"] == "total"),
        None
    )
    if total is None:
        raise ValueError("Missing required 'total' entry in checkout.totals")
    # UCP amounts are ISO 4217 minor units; Stripe's are the same for most
    # currencies (no "* 100"). Stripe still writes ISK and UGX with two
    # decimals, so 5400 ISK is sent as 540000. See https://docs.stripe.com/currencies
    # for the currencies where Stripe differs from ISO 4217.
    # The verifier reads 5400.0 as 5400; Stripe takes only an integer, so
    # convert the verified total.
    total = int(total)
    currency = ucp_checkout["currency"]
    amount = total * 100 if currency in {"ISK", "UGX"} else total
    return stripe.PaymentIntent.create(
        amount=amount,
        currency=currency.lower()
    )
```

### CI/CD

```yaml
# .github/workflows/verify-checkout.yml
name: Verify UCP Checkouts
on: [push]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: QWED-AI/qwed-ucp@v0.8.0
        with:
          transaction-file: tests/checkouts.json
          # Optional, with their defaults:
          amount-format: minor        # or decimal, the format before 0.7.0
          spec-version: 2026-08-25    # or 2026-04-08
          rounding-mode: half_up      # or half_even, down, up
```

`transaction-file` is a path inside the repository to a JSON file. The file holds
one UCP checkout object, or a list of them:

```json
[
  {
    "ucp": {"version": "2026-08-25"},
    "id": "order-1001",
    "currency": "USD",
    "status": "ready_for_complete",
    "tax_rate": 0.0825,
    "line_items": [{"id": "li_roses", "item": {"id": "bouquet_roses", "title": "Roses", "price": 10000}, "quantity": 1}],
    "totals": [
      {"type": "subtotal", "amount": 10000},
      {"type": "tax", "amount": 825},
      {"type": "total", "amount": 10825}
    ]
  }
]
```

The action runs the four core guards (Money, State, Structure and Line Items) on
each checkout, as `verify_checkout()` does; the standalone guards do not run. The
step passes (exit code 0) when every checkout verifies. It fails (exit code 1) when any checkout is blocked, or when
the file is missing, is not valid JSON, or is outside the repository. Each blocked
checkout is listed with its reason in the job summary, after the context the
amounts were read in. An unknown `amount-format`, `spec-version` or
`rounding-mode` fails the step. `id` is optional and only
labels the checkout in that output. When given, it must be a string or a number:
`null` or an object stops the run with an error (exit code 1). An empty list (`[]`) fails
the step too (exit code 1): a run that checks nothing is not a pass.

---

## 🔏 AttestationGuard

For environments that need cryptographic proof of verification:

```python
from qwed_ucp import AttestationGuard
import uuid

attester = AttestationGuard(
    secret_key="your-256-bit-secret",
    allow_insecure=True     # Set False in production
)

# A checkout UCPVerifier verifies (tax and line items carry their basis)
checkout = {
    "ucp": {"version": "2026-08-25"},
    "currency": "USD",
    "status": "incomplete",
    "tax_rate": 0.0825,
    "line_items": [{"id": "li_roses", "item": {"id": "bouquet_roses", "price": 10000}, "quantity": 1}],
    "totals": [
        {"type": "subtotal", "amount": 10000},
        {"type": "tax", "amount": 825},
        {"type": "total", "amount": 10825},
    ],
}
attempt_id, nonce = str(uuid.uuid4()), str(uuid.uuid4())

attestation = attester.sign_checkout(
    checkout=checkout,
    verification_result=None,        # optional; it can stop signing, never allow it
    transaction_attempt_id=attempt_id,
    request_nonce=nonce,
    session_id="sess_abc123"
)

if not attestation.verified:
    # The checkout did not verify: no token was issued.
    raise RuntimeError(attestation.error)

# attestation.token is a signed JWT for this verified checkout.
# The receiving service checks it with the same attempt and nonce,
# and against the checkout it is about to act on:
check = attester.verify_attestation(
    attestation.token,
    expected_transaction_attempt_id=attempt_id,
    expected_request_nonce=nonce,
    expected_checkout=checkout,
)
if not check.verified:
    raise RuntimeError(check.error)  # bad signature, wrong context or checkout, replay, or not a verified checkout
```

- `sign_checkout` verifies the checkout itself (with `UCPVerifier`, or the
  verifier passed as `AttestationGuard(verifier=...)`, which it trusts
  completely) and signs only a checkout that verifies. A verifier passed in
  must return a result as `UCPVerifier.verify_checkout` records it (its
  context, its four guards in order, and the checkout's hash), so that its
  Verification Context document admits the checkout; a wrapper that
  returns `UCPVerifier`'s result does. The checkout must be
  plain JSON values (no subclasses, tuples, NaN or infinity). A
  `verification_result` passed in never makes a checkout verify; one not
  marked verified stops the signing. `guards_passed` is ignored: the token
  lists the verifier's guards.
- `verify_attestation` returns `verified=True` only for a token from this
  key and issuer, unexpired, not consumed before, with `verified: true` and
  `status: "VERIFIED"`, issued in this guard's context (`amount_format`,
  `spec_version` and `rounding_mode`; the guard takes its verifier's, or
  `AttestationGuard(amount_format=...)`). Tokens issued before 0.4.0 have no
  `status`, and tokens issued before 0.7.0 no `context` (and the issuer
  `qwed-ucp-attestation`; 0.7.0 issues `qwed-ucp-attestation/v2`): both are
  refused, and so are `v2` tokens, whose `checkout_hash` is another encoding.
  A token must also name its document (`verification_context`: exactly
  `spec_version` `"1.0"` and a `sha256:` `proof_ref`). Pass
  `expected_checkout`: without it, a token shows that *a* checkout verified
  for this attempt and nonce, not which one.
- `create_receipt` records the same verdict: `verified` is true only for a
  checkout the verifier verifies. It carries the verifier's
  [Verification Context document](#verification-context-document)
  (`verification_context`) in place of the fixed `engine` and
  `verification_mode` labels. Its admission agrees with the receipt:
  `ADMIT` when the receipt is verified, and `DENY` for a checkout that does
  not verify (a failed checkout's receipt carries its `DENY` document). The
  receipt carries `None` only when no document agrees with it: the caller
  marked the result failed, the verifier read another context, or its
  document names another checkout.
- The token's `checkout_hash` is the hash the document names (`"sha256:"`
  and the canonical JSON), and its `verification_context` claim holds the
  document's `spec_version` and `proof_ref`. A checkout is signed only when
  the verifier's document admits it and names this checkout. One JSON value
  is one checkout: key order, `100` and `100.0`, `0` and `-0.0` hash alike
  (the guards read them alike); any other value is another checkout. A
  checkout the encoding cannot hold (a lone surrogate, NaN, nesting deeper
  than 64) or holding any
  number beyond ±2**53 (an integer and the double that holds it encode
  alike but the guards read them as two amounts) is not signed.

`transaction_attempt_id` and `request_nonce` are **required** for context
binding. Set `QWED_ATTESTATION_SECRET` env var instead of passing
`secret_key` in code.

### Each token verifies once

`verify_attestation` consumes a token (unless `consume=False`, which only
checks that it is unconsumed), and records its id in a consume-once registry:

- The default, `InMemoryConsumedAttestationRegistry`, belongs to one guard in
  one process. It keeps an id for the time its token had left, and at least
  an hour, plus 60 seconds, on the monotonic clock (a wall clock that jumps
  does not drop it early), so it holds about the last hour's tokens. A token
  that has expired by the time it is consumed is refused. It holds at most `max_entries`
  ids (100,000 by default); when full it refuses new tokens rather than
  forget an id whose token could still be replayed.
- **Several workers, processes or hosts that verify tokens of the same key
  must share one registry.** With a registry each, a token consumed on one
  worker verifies again on another. Restarting the process empties the
  default registry.
- **Create the guard once and reuse it.** A guard made per request gets a new,
  empty default registry, so no token is ever seen as consumed.

Pass a shared registry as `consumed_registry`. Any object with these two
methods works; it must consume atomically, and refuse a token whose
`expires_at` has passed:

```python
import redis
from qwed_ucp import AttestationGuard

# Expiry check and SET NX in one atomic step, on Redis's own clock.
_CONSUME = """
local left = tonumber(ARGV[1]) - tonumber(redis.call('TIME')[1])
if left <= 0 then return 0 end
if redis.call('SET', KEYS[1], 1, 'NX', 'EX', math.max(left, 3600) + 60) then return 1 end
return 0
"""

class RedisConsumedAttestations:
    """Consume-once ids in Redis, shared by every worker."""

    def __init__(self, client, prefix="qwed-ucp:attestation:"):
        self.client, self.prefix = client, prefix
        self._consume = client.register_script(_CONSUME)

    def consume(self, attestation_id: str, expires_at: int) -> bool:
        # 1 only for the first caller, while the token is unexpired. Kept at least an hour and a minute.
        return self._consume(keys=[self.prefix + attestation_id], args=[expires_at]) == 1

    def is_consumed(self, attestation_id: str) -> bool:
        return self.client.exists(self.prefix + attestation_id) == 1

attester = AttestationGuard(consumed_registry=RedisConsumedAttestations(redis.Redis()))
```

A token is refused when `consume` returns anything but `True`, when
`is_consumed` returns anything but `False`, or when either raises (for
example, the store is unreachable).

---

## 🏷️ Trust Status

QWED-UCP v0.3.0+ exposes a typed `TrustStatus` enum on every verification
result, replacing the old `verified: bool`-only model:

| State | Meaning |
|-------|---------|
| `VERIFIED` | Deterministic proof succeeded under supported conditions |
| `FAILED` | Proof was attempted and disproved (e.g. totals mismatch) |
| `UNVERIFIABLE` | Proof could not be established (e.g. missing proof basis) |
| `UNSUPPORTED` | Input or state is outside supported semantics |
| `PARTIAL` | Some checks ran, but no final verdict is justified |
| `ENGINE_ERROR` | A verifier dependency or the runtime crashed |
| `QUARANTINED` | Reserved for policy-level rejection |

`verified: bool` is preserved as a backward-compatible derived field:
`result.verified == True` only when `result.status == TrustStatus.VERIFIED`.

---

## 🔒 Security & Privacy

> **Your checkout data never leaves your machine.**

| Concern | QWED-UCP Approach |
|---------|-------------------|
| **Data Transmission** | No API calls, no cloud processing |
| **Storage** | Nothing stored — pure computation |
| **Dependencies** | Local-only (Decimal, JSON Schema, PyJWT, Starlette) |
| **PCI Compliance** | No cardholder data processed |

Perfect for: e-commerce with strict privacy requirements, transactions
containing PII, PCI-DSS compliant environments.

---

## 🗺️ Roadmap

### v0.8.0 (Current)

> **Upgrading.** 0.8.0 changes what is issued and what is refused:
> - **Attestation tokens are `v3`.** `v2` tokens are refused, and `v2`
>   readers refuse `v3` tokens: upgrade the services that check tokens
>   together with the ones that issue them. A token issued before the
>   upgrade must be issued again.
> - **`qwed_ucp.verifier` is removed.** Importing it raises `ImportError`;
>   use `qwed_ucp.UCPVerifier`. The module itself is to be removed in 0.9.0.
> - **The Express middleware needs Node.js 14.18+ or 16+** (not 15).
> - **Express refuses what Python refused** (see below): a checkout your
>   Express service admitted may now be `FAILED`. The Python Structure Guard
>   also refuses a currency with a trailing newline (`"USD\n"`).
> - **The decimal format is deprecated.** `amount_format="decimal"`
>   (`amountFormat: 'decimal'`, `amount-format: decimal`) now warns, and is
>   to be removed in 1.0.0. Convert amounts to minor units.

- [x] The decimal amount format is deprecated, as 0.7.0 announced. Python
      issues a `DeprecationWarning` wherever it is asked for (a verifier, a
      guard, a `ReadingContext`, the FastAPI middleware), pointing at the
      integrator's line (for `QWEDUCPMiddleware`, which Starlette builds on
      the first request, at Starlette's); Express emits one
      `DeprecationWarning` per process, however many copies of the package
      are loaded (`QWED_UCP_DECIMAL_FORMAT`). Verdicts are unchanged. It is to be
      removed in 1.0.0.

- [x] A soundness eval gates every release (`evals/`, see
      [evals/README.md](evals/README.md)): checkouts with a known answer,
      every advisory's reproduction among them, run through the Python
      verifier and the Express middleware. The release's code runs only in
      the two runners, which write raw results; the report is built and
      judged by code that never imports it. A release is drafted, evaluated
      by `eval.yml` on `main`, which attests the report and attaches it to
      the draft, and only then published. `publish.yml` and `publish-npm.yml`
      publish to PyPI and npm only if the release carries a report for the
      commit they publish with no false accepts, no disagreements between
      the two implementations and no errors. A tag released before the gate
      has no report and can no longer be published again by hand. The
      publish workflows call the gate pinned to the commit that last changed
      it, never the release commit's own copy; a change to the gate moves the
      pin.

- [x] The legacy Commerce Controller is removed (#87). Its
      `qwed_ucp.verifier.UCPVerifier` returned `verified: True` for a
      checkout it did not check: it skipped the money check without
      `grand_total`, and the state check without `status` or without
      `intent`). Importing `qwed_ucp.verifier` now
      raises `ImportError` naming `qwed_ucp.UCPVerifier`; the module is to be
      removed in 0.9.0. `guards/money_guard.py` and `guards/state_guard.py`, which
      only it used, are gone, with their stale SymPy and Z3 docstrings (#42)
- [x] A [Verification Context document](#verification-context-document)
      (qwed-verification spec v1.0) from every full checkout result:
      `UCPVerificationResult.to_verification_context()` and Express
      `toVerificationContext(result)` (#80). Results carry the checkout's
      canonical hash (`checkout_hash`, Express `checkoutHash`). Standalone
      guard results and `verify_totals_only()` have no document.
- [x] Attestation tokens are issued by `qwed-ucp-attestation/v3`: their
      `checkout_hash` is the canonical JSON hash (`"sha256:..."`, RFC 8785)
      instead of `json.dumps` with sorted keys, and they carry the document's
      `proof_ref` (`verification_context`) instead of `engine` and
      `verification_mode`; a token without that claim is refused. The
      receipt carries the document when it is about this checkout. A
      checkout holding a number beyond ±2**53 is not hashed or signed: an
      integer and the double that holds it encode alike but read as two
      amounts. `v2` tokens are refused, and `v2` readers refuse `v3` tokens:
      upgrade the services that check tokens with the ones that issue them.
- [x] The Express middleware needs Node.js 14.18+ or 16+ (was 14.0+): it
      loads `node:crypto` by the `node:` scheme, which `require` reads from
      16.0 and, backported, from 14.18, but not in 15.
- [x] Python and Express write the same Verification Context document, byte
      for byte once canonicalised, `proof_ref` included. Express
      `verifyCheckoutLocally` runs the Python guards in the Python order
      (Money, State, Structure, Line Items): its new `verifyStructure` reads
      the money fields of the UCP schema as the Python Structure Guard does,
      and replaces the Currency Guard there (`verifyCurrency` is still
      exported). Express now refuses what Python refused: a lowercase or
      malformed currency, a status outside the format's list, a non-integer
      amount, price or quantity in the minor format, and in the decimal
      format an amount given as text or a line item without a string `id`.
      The document's `proof.configuration` no longer has `implementation`.
      The Structure Guard refuses a currency with a trailing newline
      (`"USD\n"`), which its pattern let through (the Money Guard already
      refused such a checkout). The decimal State Guard reads as Python in
      Express too: a status that is not text is `FAILED` instead of throwing,
      and `"status": null` is no longer read as no status. In Python a
      truthy `line_items` that is not a list (`5`) no longer ends the State
      Guard in `ENGINE_ERROR`.

### v0.7.1

> **Security fix** ([GHSA-4342-qxrc-jf58](https://github.com/QWED-AI/qwed-ucp/security/advisories/GHSA-4342-qxrc-jf58)).
> In the minor format, 0.7.0 returned `VERIFIED` for a checkout with no
> `line_items` or no `ucp.version`. Upgrading:
> - A checkout must declare `ucp.version`; one without it is now
>   `UNVERIFIABLE`. Add `"ucp": {"version": "2026-08-25"}` (or your
>   configured `spec_version`) to checkouts that leave it out.
> - A checkout must carry `line_items`; one without them is now `FAILED`.
> - Attestation tokens are not checked again: one that 0.7.0 issued for such
>   a checkout is accepted until it expires (one hour). Rotate the signing
>   key when you upgrade to refuse them at once.

- [x] Minor format: a checkout with no `ucp`, `ucp: {}`, `ucp: null` or no
      `ucp.version` is `UNVERIFIABLE` (0.7.0 read it as the configured
      version and could return `VERIFIED`). It is `UNVERIFIABLE`, not
      `FAILED`, because it is the same case as a version this verifier does
      not read: the amounts may be right, but there is no version to read
      them against. A malformed version, or a `ucp` that is not an object,
      stays `FAILED`
- [x] Minor format: a checkout with no `line_items` (or `null`) is `FAILED`
      in the Line Items Guard and the Structure Guard (0.7.0 returned
      `VERIFIED` for any subtotal). UCP requires `line_items`, and without
      them the subtotal has no basis, as with an empty list. The decimal
      format is unchanged
- [x] Python and Express agree on both, on the specification's
      `chk_fasteners_1` with each field removed, `null`, `{}` or of the
      wrong type (`tests/fixtures/basis_parity_ucp_3.json`)

### v0.7.0

> **Behaviour change.** Amounts are read as UCP defines them: signed integers
> in minor units (#77). A checkout in the old decimal format (`"amount":
> 108.25`) no longer verifies by default.
>
> Upgrading:
> - If your checkouts follow UCP (`ucp.version` 2026-04-08 or later), there is
>   nothing to convert. Their discounts are negative, as UCP writes them, and
>   are now read that way (0.6.1 refused them). The verifier reads one
>   version, 2026-08-25 by default: for checkouts tagged 2026-04-08, set
>   `spec_version="2026-04-08"` (`specVersion`, `spec-version`), or they are
>   `UNVERIFIABLE`.
> - If you send decimal amounts, convert them to minor units (`108.25` USD →
>   `10825`, `1.235` KWD → `1235`), or pass `amount_format="decimal"`
>   (`amountFormat: 'decimal'`, `amount-format: decimal`) to keep the old
>   reading. The decimal format reads only checkouts with no `ucp.version`:
>   a decimal checkout that carries one is `UNVERIFIABLE`, so drop the tag or
>   convert the amounts. The decimal format is to be deprecated in 0.8.0 and
>   removed in 1.0.0.
> - The Python guards read amounts, rates and quantities within the bounds the
>   Express middleware already used (#83), and refuse:
>   - text longer than 64 characters, or written with an exponent beyond ±64;
>   - an integer amount whose nearest float is ±1e65 or beyond, as Express
>     reads a JSON integer as a float (`10**65 - 1` rounds to `1e+65` and is
>     refused too);
>   - in the decimal format, a quantity past 2**53 − 1.
>
>   Express gave these verdicts in 0.6.1 already. In the decimal format (a
>   checkout with no `ucp.version`), a Python caller can still pass a larger
>   amount as a `Decimal`; the minor format takes only integers up to
>   2**53 − 1.
> - Statuses are UCP's: `canceled` (not `cancelled`); `failed` is gone. A
>   checkout must have a status.
> - Line items carry their price in `item.price`. A top-level `price` is no
>   longer read (`UNVERIFIABLE`).
> - If your business rounds other than half up, set `rounding_mode`.
> - Attestation tokens from 0.6.1 carry no context and are refused: issue new
>   ones after upgrading. Tokens from 0.7.0 carry a new issuer
>   (`qwed-ucp-attestation/v2`), so a 0.6.1 reader refuses them rather than
>   trusting a verdict whose amounts it would read differently. Tokens do not
>   cross the upgrade in either direction: upgrade the services that check
>   tokens together with the ones that issue them.
> - Express: `verifyCheckoutLocally`, `verifyTotalsMath`, `verifyLineItems`
>   and `verifyState` take the options as their second argument.

- [x] Minor units, signs and the sum check as the specification defines them;
      `items_discount`, repeated types and business-defined types are read
      (#77)
- [x] `discounts.applied` split between `discount` and `items_discount` by its
      allocations, and the line items' `items_discount` checked against the
      checkout's (Discount extension)
- [x] `price × quantity × 10^-scale` per line with `quantity_unit` (2026-08-25),
      and each line's own `totals` checked
- [x] Configurable `rounding_mode` (`half_up`, `half_even`, `down`, `up`) and
      pinned `spec_version`; every result and attestation token records the
      context (#23)
- [x] UCP checkout statuses and their rules in the State Guard; the money
      fields of the UCP schema in the Structure Guard
- [x] GitHub Action inputs `amount-format`, `spec-version` and
      `rounding-mode`
- [x] Python and Express reach the same verdict on every case in
      `tests/fixtures/basis_parity*.json`, now including the specification's
      own examples, and on amounts, rates and quantities at the bounds Express
      reads them within (#83). In the decimal format, between 2**53 and 1e65,
      Python reads an integer amount exactly and Express as a float, so the
      two can still differ there (`10**64` and `10**64 + 1` are equal to
      Express); the minor format refuses both past 2**53 − 1
- [x] The minor-format readers and discount checks split into smaller
      functions, with no verdict change (#79)

### v0.6.1

- [x] The GitHub Action fails closed on a file that verifies nothing: an
      empty list (`[]`) now exits 1 instead of passing the step, and the job
      summary says so (#74). Workflows pinned to `@v0.6.0` keep the old
      behaviour until they move to `@v0.6.1`
- [x] The Action writes its job summary as UTF-8, so a blocked checkout's
      reason is no longer lost on a non-UTF-8 locale (#74)
- [x] CI runs the repository's own Action on sample checkouts: verified
      checkouts must pass, a wrong tax and an empty list must fail (#74)
- [x] The Action's image holds only the package, its lock and the entrypoint
      (`.dockerignore`): tests, `.git` and samples stay out (#42, #74)
- [x] README: the GitHub Action example runs as written, and names the
      checkouts file it reads (#73)

### v0.6.0

> **Behaviour change.** Some checkouts that verified in 0.5.0 are now
> `UNVERIFIABLE` (a basis field that cannot be checked) or `FAILED` (an amount
> that disagrees with its basis). See
> [What each amount is checked against](#what-each-amount-is-checked-against)
> for the basis each component needs.
>
> Upgrading: send `tax_rate` (a fraction) or, for tax split by rate,
> `tax_lines` / `tax_breakdown` instead (each basis given is checked, and
> lines rounded one by one need not equal the total rate rounded once); send
> `tax_basis` when the checkout also has a discount, fulfillment or fee; send
> `discount_rate` or
> `discounts.applied` for a discount, `fees` for a fee and `shipping` for a
> fulfillment amount; give every line item a price. Fields such as
> `discount_code` or `fee_type` alone are no longer enough.

- [x] Every amount is worked out again from its basis; a basis field that is
      merely present no longer verifies anything (GHSA-g77m-w2x6-53mh):
  - tax = `tax_rate` × the base named by `tax_basis` (exact names only), and
    `tax_lines` / `tax_breakdown` lines each at their rate and adding up
  - discount = `discount_rate` × subtotal (a fraction, `0.10`), or
    `discounts.applied` adding up; never more than the subtotal
  - fee and fulfillment add up to their itemised `fees` and `shipping`
  - a rate that is not a number from 0 to 1 (`"yes"`, `10`, NaN) is
    `UNVERIFIABLE`; `discount_code`, `fee_type`, `shipping_address` and the
    like prove nothing on their own
- [x] `verify_checkout()` runs the Line Items Guard as a fourth core guard:
      the subtotal must equal the line items, and the attestation signs only
      a checkout that passes it. The FastAPI middleware therefore runs it
      even with `use_advanced_guards=False`, which no longer turns it off
- [x] Line Items Guard reads `SUBTOTAL` without case, refuses a subtotal given
      twice, and is `UNVERIFIABLE` for a line with no price
- [x] Money Guard refuses a total type given twice, a missing amount and a
      negative amount
- [x] Express Money and Line Items guards apply the same rules in exact
      decimal arithmetic (the line items no longer use floats with a 0.01
      tolerance); verdicts match the Python guards case for case, and every
      guard result and `verifyCheckoutLocally()` carry a `status`
      (`VERIFIED`, `FAILED` or `UNVERIFIABLE`). As in Python, the Express
      middleware now refuses a currency code it does not know, an amount
      finer than the currency allows (`1.005` USD), a negative amount, and a
      line item with no price (0.5.0 read a missing price as 0)
- [x] Property tests (Hypothesis) for tax, discount, tax lines, itemised
      amounts and line items

### v0.5.0
- [x] Express middleware Money guard fails closed: a checkout with no totals,
      no subtotal or total, an amount that is neither a finite number nor
      plain decimal text, or an unknown or repeated type is refused, and the
      total is compared exactly
      (GHSA-mccg-p55f-q8fp)
- [x] FastAPI middleware gate reads the routed path (`scope["path"]`) and
      matches without case: `/CHECKOUT`, `/tenantA%23/checkout` and a poisoned
      `Host` no longer skip verification (#40, #43)
- [x] `block_on_failure=False` needs `acknowledge_fail_open=True` and logs each
      failed checkout it lets through (#40)
- [x] Starlette 1.0.1 or later (CVE-2026-48710) (#43)
- [x] Express middleware gate reads the full path (`req.originalUrl`) and
      matches without case: mounting under a prefix or `/CHECKOUT` no longer
      skip verification; `blockOnFailure: false` needs `acknowledgeFailOpen: true`;
      tests run on Express 4 and 5 in CI (#45)
- [x] Consume-once registry for attestations: shareable across workers
      (`consumed_registry`), ids dropped after their token expires, bounded
      and refusing when full (#41)
- [x] Amounts use each currency's ISO 4217 minor units (KWD 3, USD 2, CLP 0)
      on the core path and in every guard; an unknown code is unverifiable;
      computed amounts round half up everywhere, and claimed amounts are never
      rounded before they are compared, so a sub-cent subtotal no longer hides
      a one-cent overcharge (#50)

### v0.4.0
- [x] AttestationGuard signs only a checkout it verifies itself, and a token
      verifies only when it attests a verified checkout (GHSA-qfqr-mpqv-rhrv, #41)
- [x] `verify_attestation(expected_checkout=...)` binds a token to the checkout acted on
- [x] CI builds the Docker image and runs the tests on its Python (3.15)
- [x] certifi 2026.11.20 (drops the compromised emSign roots)

### v0.3.0
- [x] UCPVerifier with 3 core guards (Money, State, Structure)
- [x] All 10 guards shipped and tested
- [x] TrustStatus enum on every result
- [x] FastAPI middleware (fail-closed on unparseable bodies)
- [x] Express.js middleware
- [x] AttestationGuard with context-bound JWT + replay protection

### In Progress
- [ ] Multi-currency support (exchange rates)
- [ ] Subscription/recurring payment validation
- [ ] TypeScript/npm SDK

### Planned
- [ ] Shopify webhook integration
- [ ] Stripe Checkout session verification
- [ ] WooCommerce plugin
- [ ] Real-time cart verification API

---

## ❓ FAQ

<details>
<summary><b>Is QWED-UCP free?</b></summary>

Yes! Apache 2.0 license. Use it in commercial products, modify it, distribute it — no restrictions.
</details>

<details>
<summary><b>Does it handle floating-point precision issues?</b></summary>

Yes. UCP amounts are integers in minor units, worked with as Python integers
and `Decimal`s (`BigInt`s in Express), so there are no
`0.1 + 0.2 = 0.30000000000000004` issues. A rate times an amount is worked out
exactly and rounded once, with the configured rounding mode.

In the decimal format (`amount_format="decimal"`):

- Each currency has its ISO 4217 minor units: 2 decimal places for USD and
  IDR, 3 for KWD, BHD and the other dinars, 0 for JPY, CLP and KRW. A checkout
  with no currency is checked at 2 places. An unknown code (or a look-alike
  such as Cyrillic `КWD`) cannot be verified.
- Every computed amount is rounded to those minor units. `MoneyGuard` and
  `LineItemsGuard` (and so `UCPVerifier`) use the configured `rounding_mode`,
  half up (`ROUND_HALF_UP`) by default: with `rounding_mode="half_even"`,
  0.125 USD of tax is 0.12, not 0.13. The standalone Currency, Discount, Fee,
  Refund and Tip guards take no `rounding_mode` and always round half up.
- A claimed amount is never rounded. A subtotal of `10.005` USD is refused,
  not read as `10.01`. A line total may be the exact product (`0.125`) or
  its rounded value (`0.13`).
- Arithmetic runs exactly in its own decimal context, so your program's
  `decimal` precision or rounding settings never change a verdict.
- An amount given as a string must be plain ASCII decimal text: `"1_000"`,
  `" 10"` and digits from other scripts are refused, not read as numbers.
- The standalone guards take the currency: `FeeGuard(currency="KWD")`,
  `MoneyGuard().verify_tax_rate(..., currency="KWD")`. Without it they use
  2 decimal places.
</details>

<details>
<summary><b>What is the UCP total formula?</b></summary>

Every entry in `totals` other than `total`, each with its sign, adds up to
`total` (UCP Checkout, "Total", "Verification"). Discounts are negative, so
this is `Total = Subtotal + Discount + Items discount + Fulfillment + Tax + Fee`
with `Discount` and `Items discount` below zero, plus any business-defined
entries.

QWED-UCP's Money Guard verifies AI outputs against this exactly, and works
each discount and charge out again from its basis
(see [What each amount is checked against](#what-each-amount-is-checked-against)).
In the decimal format the formula is
`Total = Subtotal - Discount + Fulfillment + Tax + Fee`, every amount positive.
</details>

<details>
<summary><b>Can I use it without Google UCP?</b></summary>

Yes! The guards work with any JSON checkout format that has a `totals` array
with `type` and `amount` fields.
</details>

<details>
<summary><b>How fast is verification?</b></summary>

Sub-millisecond to low milliseconds per checkout, depending on the guard set.
The Decimal math engine is optimized for currency calculations.
</details>

<details>
<summary><b>Does QWED-UCP expose TrustStatus in the Python SDK?</b></summary>

Yes. `qwed_ucp.TrustStatus` is a 7-state enum on every result dataclass.
The `verified: bool` field is preserved for backward compatibility.
</details>

---

## 🔗 Related QWED Packages

| Package | Purpose |
|---------|---------|
| [qwed-verification](https://github.com/QWED-AI/qwed-verification) | Core verification engine |
| [qwed-finance](https://github.com/QWED-AI/qwed-finance) | Banking & financial verification |
| [qwed-legal](https://github.com/QWED-AI/qwed-legal) | Legal contract verification |
| [qwed-infra](https://github.com/QWED-AI/qwed-infra) | Infrastructure-as-code verification |
| [qwed-tax](https://github.com/QWED-AI/qwed-tax) | Tax compliance verification |
| [qwed-mcp](https://github.com/QWED-AI/qwed-mcp) | Claude Desktop MCP integration |
| [qwed-open-responses](https://github.com/QWED-AI/qwed-open-responses) | OpenAI Responses API guards |

---

## 🔗 Links

| Resource | Link |
|----------|------|
| **Universal Commerce Protocol** | [ucp.dev](https://ucp.dev) |
| **Google UCP Docs** | [developers.google.com/merchant/ucp](https://developers.google.com/merchant/ucp) |
| **QWED Documentation** | [docs.qwedai.tech](https://docs.qwedai.tech/docs/ucp/overview) |
| **QWED-AI Organization** | [github.com/QWED-AI](https://github.com/QWED-AI) |

---

## 🧑‍💻 Development

### From Source

```bash
git clone https://github.com/QWED-AI/qwed-ucp.git
cd qwed-ucp
pip install -e ".[dev]"
```

### Soundness eval

```bash
python -m evals.run --runner-cases cases.json
PYTHONPATH=src python evals/python_runner.py < cases.json > python-results.json
node evals/express_runner.js middleware/express/index.js < cases.json > express-results.json
python -m evals.run --python-results python-results.json --express-results express-results.json
```

See [evals/README.md](evals/README.md) for the cases and how a release gets
its report before it is published.

### Running Tests

```bash
pytest tests/ -v                # All tests
pytest tests/ -v --cov=src/qwed_ucp --cov-report=html  # With coverage
pytest tests/test_money_guard.py -v  # Single guard
```

### Linting

```bash
ruff check src/ tests/ evals/
```

---

## 📄 License

Apache 2.0 — See [LICENSE](LICENSE)

Redistributions keep the attribution in [NOTICE](https://github.com/QWED-AI/qwed-ucp/blob/main/NOTICE), and [TRADEMARKS.md](https://github.com/QWED-AI/qwed-ucp/blob/main/TRADEMARKS.md) says how the QWED name and logo may be used.

---

<div align="center">

**Built with ❤️ by [QWED-AI](https://github.com/QWED-AI)**

*"AI agents shouldn't guess at math. QWED makes commerce verifiable."*

</div>
