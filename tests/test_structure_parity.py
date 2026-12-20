"""The Structure Guard, Python and Express, reach the same verdict.

Both verifiers run the Money, State, Structure and Line Items Guard, in that
order, so they write the same Verification Context document. Express ports
the Python SchemaGuard's default schemas by hand (``verifyStructure``); this
file runs variants of every value those schemas read through both and
requires the same verdict, and the same verdict from every guard of the whole
pipeline.

Out of scope: integers no double holds (beyond ±2^53 the two read different
numbers, and the checkout has no canonical hash, so its document is BLOCKED
in both), and NaN or infinity, which JSON cannot carry.
"""

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from qwed_ucp import UCPVerifier
from qwed_ucp.guards._money import MAX_SAFE_INTEGER
from qwed_ucp.guards.schema import SchemaGuard

EXPRESS = Path(__file__).parent.parent / "middleware" / "express"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Reads a list of [options, checkout] from the file named on the command line
# and prints, for each, the Structure verdict and every guard's verdict.
SCRIPT = """
const fs = require('fs');
const m = require(process.argv[1]);
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = cases.map(([o, checkout]) => {
    const options = { amountFormat: o.amount_format };
    return [m.verifyStructure(checkout, options).status,
        m.verifyCheckoutLocally(checkout, options).details.map(d => [d.guard, d.status])];
});
process.stdout.write(JSON.stringify(out));
"""

MINOR_CHECKOUT = {
    "ucp": {"version": "2026-08-25"},
    "status": "ready_for_complete",
    "currency": "USD",
    "line_items": [{"id": "li_1", "item": {"id": "v", "price": 5000}, "quantity": 2}],
    "totals": [{"type": "subtotal", "amount": 10000}, {"type": "total", "amount": 10000}],
}
DECIMAL_CHECKOUT = {
    "status": "ready_for_complete",
    "currency": "USD",
    "line_items": [{"id": "li_1", "quantity": 2, "price": 50}],
    "totals": [{"type": "subtotal", "amount": 100}, {"type": "total", "amount": 100}],
}
BASES = {"minor": MINOR_CHECKOUT, "decimal": DECIMAL_CHECKOUT}

MAX = MAX_SAFE_INTEGER
CURRENCIES = [
    "USD", "usd", "Usd", "USD ", " USD", "\tUSD", "USD\n", "USD\r\n", "US\nD", "U\u200bSD", "USD\u200b",
    "\u0405SD", "U\u0405D", "\u0391UD", "\uff35\uff33\uff24", "U_D", "U-D", "U SD", "", "US", "USDT",
    "\u00dcSD", None, 840, True, ["USD"], {"code": "USD"},
]
STATUSES = [
    "incomplete", "requires_escalation", "ready_for_complete", "complete_in_progress", "completed",
    "canceled", "cancelled", "failed", "READY_FOR_COMPLETE", "ready_for_complete ", "ready-for-complete",
    "readyforcomplete", "ready_for_complete\n", "r\u0435ady_for_complete", "", None, 1, ["completed"],
]
NUMBERS = [
    0, -0.0, 1, -1, 1.0, 1.5, 0.01, MAX, MAX + 1, -MAX, -MAX - 1, MAX - 1, 1e20, 10**20,
    "100", "", True, False, None, [], {}, [100],
]
TYPES = ["subtotal", "SUBTOTAL", "Subtotal", "sub total", "sub_total", "subtotal ", "", "tip", 1, None, True]
LINE_IDS = ["li_1", "", 1, None, ["li_1"]]
ORDERS = [None, "ord_1", 1, [], {}, {"id": "o"}, {"id": 1}, {"status": None}, {"status": "x", "id": "o"}]
CONTAINERS = [None, "x", 1, {}, [], [1], [None], [[]], ["subtotal"]]


def _with(base, change):
    checkout = copy.deepcopy(base)
    change(checkout)
    return checkout


def _set(path, value):
    def change(checkout):
        target = checkout
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
    return change


def _drop(path):
    def change(checkout):
        target = checkout
        for key in path[:-1]:
            target = target[key]
        target.pop(path[-1], None)
    return change


def variants():
    for fmt, base in BASES.items():
        options = {"amount_format": fmt}
        price = ("line_items", 0, "item", "price") if fmt == "minor" else ("line_items", 0, "price")
        yield options, base
        for value in CURRENCIES:
            yield options, _with(base, _set(("currency",), value))
        for value in STATUSES:
            yield options, _with(base, _set(("status",), value))
        for value in NUMBERS:
            yield options, _with(base, _set(("totals", 0, "amount"), value))
            yield options, _with(base, _set(("line_items", 0, "quantity"), value))
            yield options, _with(base, _set(price, value))
        for value in TYPES:
            yield options, _with(base, _set(("totals", 0, "type"), value))
        for value in LINE_IDS:
            yield options, _with(base, _set(("line_items", 0, "id"), value))
        for value in ORDERS:
            yield options, _with(base, _set(("order",), value))
        for value in CONTAINERS:
            yield options, _with(base, _set(("totals",), value))
            yield options, _with(base, _set(("line_items",), value))
            yield options, _with(base, _set(("line_items", 0, "item"), value))
        for path in [("currency",), ("line_items",), ("totals",), ("status",), ("totals", 0, "amount"),
                     ("totals", 0, "type"), ("line_items", 0, "id"), ("line_items", 0, "quantity"), price,
                     ("line_items", 0, "item")]:
            yield options, _with(base, _drop(path))
        for value in [None, [], "checkout", 1]:
            yield options, value


def _express(cases, tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    module = str(EXPRESS / "qwed-ucp-middleware.js")
    run = subprocess.run([NODE, "-e", SCRIPT, module, str(path)],
                         capture_output=True, check=True, text=True, encoding="utf-8")
    return json.loads(run.stdout)


def _python(options, checkout):
    structure = SchemaGuard(amount_format=options["amount_format"]).verify(checkout).status.name
    if not isinstance(checkout, dict):
        return structure, None
    result = UCPVerifier(**options).verify_checkout(checkout)
    return structure, [[g.guard_name, g.status.name] for g in result.guards]


def _compare(cases, tmp_path):
    express = _express(cases, tmp_path)
    for (options, checkout), (structure, guards) in zip(cases, express, strict=True):
        python_structure, python_guards = _python(options, checkout)
        label = f"{options['amount_format']}: {json.dumps(checkout, ensure_ascii=True)}"
        assert structure == python_structure, label
        if python_guards is not None:
            assert guards == python_guards, label


def test_variants_reach_the_same_verdict(tmp_path):
    cases = [[options, checkout] for options, checkout in variants()]
    assert len(cases) > 300
    _compare(cases, tmp_path)


def test_the_currency_pattern_refuses_a_final_newline():
    # re.search lets "$" match before a final newline; maxLength closes it.
    for fmt in ("minor", "decimal"):
        guard = SchemaGuard(amount_format=fmt)
        for currency in ("USD\n", "USD\r\n", "USD\n\n"):
            checkout = _with(BASES[fmt], _set(("currency",), currency))
            assert guard.verify(checkout).status.name == "FAILED", (fmt, currency)
        assert guard.verify(BASES[fmt]).status.name == "VERIFIED"


def test_the_manual_fallback_reads_the_currency_as_the_schema_does():
    for fmt in ("minor", "decimal"):
        guard = SchemaGuard(amount_format=fmt)
        for currency in CURRENCIES:
            checkout = _with(BASES[fmt], _set(("currency",), currency))
            schema = guard._verify_with_jsonschema(checkout).verified
            manual = guard._verify_manual(checkout).verified
            assert manual is schema, (fmt, currency)


_SCALARS = st.one_of(
    st.none(), st.booleans(), st.integers(-(2**60), 2**60),
    st.floats(allow_nan=False, allow_infinity=False, min_value=-1e300, max_value=1e300),
    st.sampled_from(CURRENCIES[:20] + STATUSES[:14] + TYPES[:8]),
    st.text(max_size=6),
)
_ENTRY = st.dictionaries(
    st.sampled_from(["type", "amount", "id", "quantity", "price", "item", "status"]),
    st.one_of(_SCALARS, st.dictionaries(st.sampled_from(["price", "id"]), _SCALARS, max_size=2)),
    max_size=5,
)
_CHECKOUT = st.fixed_dictionaries(
    {},
    optional={
        "ucp": st.just({"version": "2026-08-25"}),
        "currency": st.one_of(st.sampled_from(CURRENCIES[:20]), _SCALARS),
        "status": st.one_of(st.sampled_from(STATUSES), _SCALARS),
        "totals": st.one_of(st.lists(st.one_of(_ENTRY, _SCALARS), max_size=3), _SCALARS),
        "line_items": st.one_of(st.lists(st.one_of(_ENTRY, _SCALARS), max_size=3), _SCALARS),
        "order": st.one_of(_ENTRY, _SCALARS),
    },
)


@settings(max_examples=10, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.tuples(st.sampled_from(["minor", "decimal"]), _CHECKOUT), min_size=40, max_size=40))
def test_any_checkout_reaches_the_same_structure_verdict(tmp_path, batch):
    cases = [[{"amount_format": fmt}, checkout] for fmt, checkout in batch]
    express = _express(cases, tmp_path)
    for (options, checkout), (structure, _) in zip(cases, express, strict=True):
        assert structure == _python(options, checkout)[0], (options, checkout)
