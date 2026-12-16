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

## What It Verifies

| Guard | Verification |
|-------|-------------|
| **Currency** | Valid ISO 4217 codes (USD, EUR, JPY, etc.) |
| **Money** | `total = subtotal - discount + fulfillment + tax + fee`, exactly, with each component worked out again from its basis |
| **State** | Valid checkout state transitions |
| **Line Items** | `price × quantity = line_total`, and the lines add up to the subtotal exactly |

## What the Money guard refuses

A checked request must carry its totals. The Money guard refuses:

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
| `fee` | `fees: [{ amount }]` adding up |
| `fulfillment` | `shipping: [{ amount }]` adding up |

Rates are fractions from 0 to 1 (`0.0825` is 8.25%). Computed amounts round
half up to the currency's minor units. `discount_code`, `fee_type`,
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
  currency: 'USD',
  tax_rate: 0.0825,
  totals: [
    { type: 'subtotal', amount: 100.00 },
    { type: 'tax', amount: 8.25 },
    { type: 'total', amount: 108.25 }
  ]
});

console.log(result.verified); // true
console.log(result.status);   // 'VERIFIED'; 'FAILED' with tax 8.00, 'UNVERIFIABLE' without tax_rate
```

## Links

- **Documentation:** [docs.qwedai.tech/docs/ucp/overview](https://docs.qwedai.tech/docs/ucp/overview)
- **GitHub:** [QWED-AI/qwed-ucp](https://github.com/QWED-AI/qwed-ucp)
- **Python Package:** [pip install qwed-ucp](https://pypi.org/project/qwed-ucp/)

## License

Apache 2.0 - see [LICENSE](LICENSE)
