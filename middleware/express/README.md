# qwed-ucp

[![npm version](https://badge.fury.io/js/qwed-ucp.svg)](https://badge.fury.io/js/qwed-ucp)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

**Verification guards for Universal Commerce Protocol (UCP) - Catch AI math errors before payment.**

When AI agents shop on behalf of users, they can make calculation errors. QWED-UCP catches these errors before payment is processed.

## Installation

```bash
npm install qwed-ucp
```

## Quick Start

```javascript
const express = require('express');
const { createQWEDUCPMiddleware } = require('qwed-ucp');

const app = express();
app.use(express.json());

// Add QWED-UCP middleware
app.use(createQWEDUCPMiddleware());

app.post('/checkout-sessions', (req, res) => {
  // If we get here, checkout is verified!
  res.status(201).json({ status: 'created' });
});

app.listen(8182);
```

## Amounts (v0.7.0)

Since 0.7.0 a checkout is read as the
[UCP checkout specification](https://ucp.dev/latest/specification/shopping/checkout/)
(2026-08-25) defines it: every amount is a signed integer in the currency's
minor units (`5000` is $50.00), worked with as a `BigInt`. The options come
from your configuration, never from the checkout:

```javascript
app.use(createQWEDUCPMiddleware({
  amountFormat: 'minor',      // default; 'decimal' reads the format before 0.7.0 (deprecated, warns once)
  specVersion: '2026-08-25',  // default; or '2026-04-08'
  roundingMode: 'half_up',    // default; or 'half_even', 'down', 'up'
}));
```

An unknown value throws a `TypeError`.

The checkout's `ucp.version`:

- minor format: it must be `specVersion`. An absent one (no `ucp`, or no
  `ucp.version`), a well-formed version that is not `specVersion`, or one
  that is not supported, is `UNVERIFIABLE`; a malformed one (`2026-1-23`, a
  number, `ucp` that is not an object) is `FAILED`. `null` counts as absent,
  for `ucp` and for `ucp.version`.
- decimal format: only for checkouts that declare no `ucp.version`. One that
  declares any version, even `specVersion`, is `UNVERIFIABLE`, because a UCP
  checkout's amounts are minor units. Every `verifyCheckoutLocally` result carries
the `context` it was read in. The rules are the Python package's: see its
README, "Amounts, spec version and rounding".

In the minor format:

- exactly one `subtotal` and one `total`; other types may repeat;
- `discount` and `items_discount` are negative, `subtotal`, `fulfillment`,
  `tax`, `fee` and `total` are not; a wrong sign is refused, never repaired;
- a business-defined type needs `display_text`, and is `UNVERIFIABLE`;
- every entry other than `total` adds up to `total`;
- every amount is an integer within ±(2^53 − 1);
- `line_items` is required: a checkout without it (or with `null`) is
  `FAILED`, as the subtotal has no basis;
- a line is `item.price × quantity × 10^-scale`, rounded once; in a line's
  own `totals` only `subtotal`, `items_discount` and `total` can be checked.
  Any other well-formed entry is `UNVERIFIABLE`. A malformed one is `FAILED`:
  a wrong sign, or a business-defined type without `display_text`.

The rest of this page describes the decimal format
(`amountFormat: 'decimal'`) where it differs.

## What It Verifies

| Guard | Verification |
|-------|-------------|
| **Money** | Every entry but `total` adds up to `total` (decimal format: `total = subtotal - discount + fulfillment + tax + fee`), exactly, with each component worked out again from its basis |
| **State** | A UCP checkout status, and what it needs: `requires_escalation` a non-empty `continue_url`; `ready_for_complete`, `complete_in_progress` and `completed` non-empty `line_items`; `completed` an `order`; `complete_in_progress` no `order` at all |
| **Structure** | The money fields of the UCP checkout schema, as the Python Structure Guard. Minor format: `currency` three capital letters; `line_items` present; `totals` and `line_items` arrays of objects; each total a string `type` and an integer `amount` within ±(2^53−1); a line's `quantity`, if given, an integer from 1 to 2^53−1, and its `item.price`, if given, an integer from 0 to 2^53−1. Decimal format: `currency` three capital letters; `line_items` not required; each total a `type` from the format's list and a JSON number `amount` of at least 0; each line a string `id`, a `quantity`, if given, an integer of at least 1, and a `price`, if given, a JSON number of at least 0; `order`, if given, an object or null. In both, `status`, if given, one of the format's statuses |
| **Line Items** | `price × quantity = line_total`, and the lines add up to the subtotal exactly |

The guards are the Python verifier's, in its order, so both reach the same
verdict for every guard. Earlier releases ran a Currency Guard
(a three-character `currency`) where Python ran the Structure Guard;
`verifyCurrency` is still exported. In the decimal format a total's amount
given as text (`"500"`) is now refused, as the Python verifier refuses it.

## What the Money guard refuses (decimal format)

A checked request must carry its totals. In the decimal format the Money
guard refuses:

- a body with no `totals`, or without a `subtotal` or a `total` entry;
- an amount that is not a finite number or plain decimal text (no spaces,
  `_`, hex, digits from other scripts, `Infinity` or `NaN`), or an entry with
  no amount;
- an amount that is negative or has more decimal places than the currency
  allows (USD 2, JPY 0, KWD 3);
- a type other than `subtotal`, `discount`, `fulfillment`, `tax`, `fee` and
  `total` (compared without case), and a type given twice.

The total must equal the sum of its parts exactly; there is no tolerance.
A route whose requests carry no totals (because the server works them out)
must be left out of `verifyPaths`, or every request to it is refused.

## What each amount is checked against

Every non-zero component is worked out again from its basis, by the same
rules as the Python package. One that disagrees is `FAILED`; one with no basis
the guard can check is `UNVERIFIABLE`. Both are refused.

| Component | Basis |
|-----------|-------|
| `tax` | `tax_rate` × the tax base, and/or `tax_lines` / `tax_breakdown`: `[{ rate, amount }]`, each at its rate, adding up to the tax |
| tax base | `tax_basis`: exactly `"subtotal"`, `"subtotal_after_discount"` or `"subtotal_after_discount_plus_fulfillment"`; may be left out only when discount, fulfillment and fee are all zero |
| `discount` | `discount_rate` × subtotal, and/or `discounts.applied: [{ amount }]` adding up; never more than the subtotal |
| `items_discount` (minor format) | the line items' own `items_discount` entries, and/or `discounts.applied` entries allocated to `$.line_items` |
| `fee` | `fees: [{ amount }]` adding up |
| `fulfillment` | `shipping: [{ amount }]` adding up |

Rates are fractions from 0 to 1 (`0.0825` is 8.25%). Computed amounts are
rounded once with `roundingMode` (half up by default): to a whole minor unit,
or in the decimal format to the currency's minor units. These bases are not
part of UCP: they must come from your own systems, never from the agent. `discount_code`, `fee_type`,
`shipping_address` and similar fields prove nothing on their own.

## Which requests are verified

`POST`, `PUT` and `PATCH` requests whose path contains `/checkout`,
`/checkout-sessions`, `/payment` or `/cart` anywhere. The middleware reads the
full path (`req.originalUrl`), so it works the same mounted globally or under a
prefix (`app.use('/checkout', createQWEDUCPMiddleware())`), and compares without
case (Express routes `/CHECKOUT` to `/checkout`), percent-encoding,
compatibility forms or zero-width characters.

A fragment anywhere in the path matches, so a path that is not a checkout
(`/api/payment-reconciliation`) may be verified too, and blocked if its body is
not a verifying checkout. Name narrower fragments in `verifyPaths` if that is
too wide.

## Configuration

```javascript
app.use(createQWEDUCPMiddleware({
  verifyPaths: ['/checkout-sessions', '/checkout'],   // an array; [] means the defaults
  verifyMethods: ['POST', 'PUT', 'PATCH'],
  blockOnFailure: true,
  onVerified: (result, req) => {
    console.log('✅ Verified:', result.guardsPassed, 'guards passed');
  },
  onFailed: (result, req) => {
    console.log('❌ Failed:', result.error);
  }
}));
```

`blockOnFailure: false` lets a checkout that fails verification reach your
handler, marked only by the `X-QWED-Verified: false` and `X-QWED-Error`
headers and a `console.warn` line. It must be asked for in so many words:

```javascript
app.use(createQWEDUCPMiddleware({ blockOnFailure: false, acknowledgeFailOpen: true }));
```

## Response Headers

| Header | Description |
|--------|-------------|
| `X-QWED-Verified` | `true` or `false` |
| `X-QWED-Guards-Passed` | Number of guards passed |
| `X-QWED-Error` | Error message (on failure) |

## Manual Verification

```javascript
const { verifyCheckoutLocally } = require('qwed-ucp');

const result = verifyCheckoutLocally({
  ucp: { version: '2026-08-25' },
  status: 'incomplete',
  currency: 'USD',
  tax_rate: 0.0825,
  line_items: [{ id: 'li_1', item: { id: 'sku_1', price: 10000 }, quantity: 1 }],
  totals: [
    { type: 'subtotal', amount: 10000 },
    { type: 'tax', amount: 825 },
    { type: 'total', amount: 10825 }
  ]
});                                            // or verifyCheckoutLocally(checkout, { amountFormat, ... })

console.log(result.verified); // true
console.log(result.status);   // 'VERIFIED'; 'FAILED' with tax 800, 'UNVERIFIABLE' without tax_rate
console.log(result.context);  // { amount_format: 'minor', spec_version: '2026-08-25', rounding_mode: 'half_up', ... }
```

## Verification Context document

`toVerificationContext(result)` returns the result as a
[QWED Verification Context](https://github.com/QWED-AI/qwed-verification/tree/main/spec)
v1.0 document, the one the Python verifier's
`result.to_verification_context()` returns for the same checkout, byte for
byte once canonicalised, `proof_ref` included. The checkout is named by `result.checkoutHash`, the SHA-256 of its
canonical JSON (RFC 8785).

```javascript
const { verifyCheckoutLocally, toVerificationContext } = require('qwed-ucp');

const document = toVerificationContext(verifyCheckoutLocally(checkout));
if (document.context.decision.admission === 'ADMIT') {
  // the checkout verified
}
```

Gate on the admission, never on the verdict: a checkout proven wrong
(`FAILED`) is `VERIFIED` with admission `DENY`; `UNVERIFIABLE` stays
`UNVERIFIABLE`. The builder checks only that the result's status,
verified flags, guards, context and hash are well formed and agree with
each other. Anything else gives a `BLOCKED` document, and so does a
checkout with no canonical encoding (a non-enumerable member, NaN, a lone
surrogate, nesting deeper than 64, a number beyond 2**53). A change that stays consistent (another
supported context or well-formed hash) or a result built by hand is not
detected: build the document from the result `verifyCheckoutLocally`
returned, unchanged. The document is not signed: its `proof_ref` shows it
is whole, not who wrote it.

`verifyCheckoutLocally` hashes the value it is given. In the middleware
that is what `express.json()` parsed, and `JSON.parse` may round an
integer beyond 2**53 - 1 to the nearest double, so Express can hash a
number other than the one sent, where Python's encoder refuses an integer
no double holds exactly.

## Links

- **Documentation:** [docs.qwedai.tech/docs/ucp/overview](https://docs.qwedai.tech/docs/ucp/overview)
- **GitHub:** [QWED-AI/qwed-ucp](https://github.com/QWED-AI/qwed-ucp)
- **Python Package:** [pip install qwed-ucp](https://pypi.org/project/qwed-ucp/)

## License

Apache 2.0 - see [LICENSE](LICENSE)
