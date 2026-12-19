"""GHSA-g77m: every amount is worked out again from its basis.

A basis field that is present proves nothing by itself: the tax must equal
rate × base, the discount rate × subtotal, the fees and shipping their
itemised amounts, the subtotal its line items. The per-case verdicts shared
with the Express middleware are in tests/fixtures/basis_parity*.json; this
file covers the core pipeline, the attestation, the FastAPI middleware and
property tests against an independent integer oracle.
"""

import copy
import secrets
import unicodedata
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from qwed_ucp.context import ROUNDING_MODES
from qwed_ucp.core import UCPVerifier
from qwed_ucp.guards.attestation import AttestationGuard
from qwed_ucp.guards.money import TAX_BASES, MoneyGuard
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware
from qwed_ucp.types import TrustStatus

CURRENCIES = {"USD": 2, "JPY": 0, "KWD": 3}


def money(minor: int, units: int) -> str:
    """An amount in minor units as decimal text (12345, 2 -> "123.45")."""
    return str(Decimal(minor).scaleb(-units))


def rate_text(numerator: int, places: int) -> str:
    return str(Decimal(numerator).scaleb(-places))


def half_up(numerator: int, denominator: int) -> int:
    """numerator / denominator rounded half up, in integers only."""
    q, r = divmod(numerator, denominator)
    return q + (1 if 2 * r >= denominator else 0)


def checkout(currency="USD", subtotal="100.00", tax="8.25", total="108.25", **extra):
    """A checkout for the full pipeline: the UCP schema wants JSON numbers."""
    co = {
        "currency": currency,
        "status": "incomplete",
        "line_items": [{"id": "a", "quantity": 1, "price": float(subtotal)}],
        "totals": [
            {"type": "subtotal", "amount": float(subtotal)},
            {"type": "tax", "amount": float(tax)},
            {"type": "total", "amount": float(total)},
        ],
        "tax_rate": 0.0825,
    }
    co.update(extra)
    return co


# ---------------------------------------------------------------------------
# The GHSA table, through the full verify_checkout() pipeline.
# ---------------------------------------------------------------------------

class TestAdvisoryCases:
    def test_tax_8_00_at_8_25_percent_fails(self):
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout(tax="8.00", total="108.00"))
        assert result.status == TrustStatus.FAILED
        assert "8.25" in result.error

    def test_tax_0_01_fails(self):
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout(tax="0.01", total="100.01")).status == TrustStatus.FAILED

    def test_tax_rate_yes_is_unverifiable(self):
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout(tax_rate="yes"))
        assert result.status == TrustStatus.UNVERIFIABLE

    def test_discount_50_at_10_percent_fails(self):
        co = checkout(tax="0", total="50.00", discount_rate=0.10)
        co["totals"].insert(1, {"type": "discount", "amount": 50.00})
        co["tax_basis"] = "subtotal_after_discount"
        assert UCPVerifier(amount_format="decimal").verify_checkout(co).status == TrustStatus.FAILED

    def test_line_items_100_subtotal_110_fails(self):
        co = checkout(subtotal="110.00", tax="9.08", total="119.08")
        co["line_items"] = [{"id": "a", "quantity": 1, "price": 100.00}]
        result = UCPVerifier(amount_format="decimal").verify_checkout(co)
        assert result.status == TrustStatus.FAILED
        line_items = next(g for g in result.guards if g.guard_name == "Line Items Guard")
        assert line_items.status == TrustStatus.FAILED
        money_guard = next(g for g in result.guards if g.guard_name == "Money Guard")
        assert money_guard.verified is True

    def test_correct_checkout_verifies(self):
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout())
        assert result.status == TrustStatus.VERIFIED
        assert [g.guard_name for g in result.guards] == [
            "Money Guard", "State Guard", "Structure Guard", "Line Items Guard"]

    def test_discount_and_tax_without_tax_basis_is_unverifiable(self):
        co = checkout(tax="7.43", total="97.43", discount_rate=0.10)
        co["totals"].insert(1, {"type": "discount", "amount": 10.00})
        assert UCPVerifier(amount_format="decimal").verify_checkout(co).status == TrustStatus.UNVERIFIABLE
        co["tax_basis"] = "subtotal_after_discount"
        assert UCPVerifier(amount_format="decimal").verify_checkout(co).status == TrustStatus.VERIFIED

    @pytest.mark.parametrize(("currency", "subtotal", "tax", "total", "ok"), [
        ("JPY", "1000", "83", "1083", True),
        ("JPY", "1000", "82", "1082", False),
        ("KWD", "10.005", "0.825", "10.830", True),
        ("KWD", "10.005", "0.826", "10.831", False),
    ])
    def test_minor_units(self, currency, subtotal, tax, total, ok):
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout(currency, subtotal, tax, total))
        assert result.status == (TrustStatus.VERIFIED if ok else TrustStatus.FAILED)


class TestStateDoesNotChangeTheVerdict:
    def test_a_verifier_reused_after_a_pass_still_refuses(self):
        verifier = UCPVerifier(amount_format="decimal")
        guard = MoneyGuard(amount_format="decimal")
        for _ in range(3):
            assert verifier.verify_checkout(checkout()).verified is True
            assert verifier.verify_checkout(checkout(tax="8.00", total="108.00")).verified is False
            assert guard.verify(checkout(tax="8.00", total="108.00")).verified is False

    def test_the_checkout_is_not_modified(self):
        co = checkout(tax="8.00", total="108.00")
        before = copy.deepcopy(co)
        UCPVerifier(amount_format="decimal").verify_checkout(co)
        assert co == before

    def test_verify_totals_only_also_recomputes(self):
        result = UCPVerifier(amount_format="decimal").verify_totals_only(checkout(tax="8.00", total="108.00"))
        assert result.status == TrustStatus.FAILED


class TestAttestation:
    def guard(self):
        return AttestationGuard(amount_format="decimal", secret_key=secrets.token_hex(32), allow_insecure=True)

    def sign(self, co):
        return self.guard().sign_checkout(
            co, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1")

    @pytest.mark.parametrize("co", [
        checkout(tax="8.00", total="108.00"),
        checkout(tax="0.01", total="100.01"),
        checkout(tax_rate="yes"),
        checkout(tax_rate=None, tax_details={"jurisdiction": "TX"}),
    ], ids=["tax-8.00", "tax-0.01", "rate-yes", "details-only"])
    def test_a_checkout_with_unproven_or_wrong_tax_is_not_signed(self, co):
        signed = self.sign(co)
        assert signed.verified is False
        assert signed.token is None

    def test_the_correct_checkout_is_signed(self):
        signed = self.sign(checkout())
        assert signed.verified is True
        assert signed.token


async def _handler(request):
    return JSONResponse({"handler_ran": True})


class TestFastAPIMiddleware:
    def client(self):
        app = Starlette(routes=[Route("/checkout", _handler, methods=["POST"])],
                        middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal")])
        return TestClient(app)

    def test_wrong_tax_is_blocked(self):
        resp = self.client().post("/checkout", json=checkout(tax="8.00", total="108.00"))
        assert resp.status_code == 422
        assert resp.headers["X-QWED-Verified"] == "false"

    def test_line_items_run_once(self):
        result = QWEDUCPMiddleware(_handler, amount_format="decimal")._verify_checkout(checkout())
        names = [d["guard"] for d in result["details"]]
        assert result["verified"] is True
        assert names.count("Line Items Guard") == 1

    def test_correct_checkout_passes(self):
        resp = self.client().post("/checkout", json=checkout())
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"handler_ran": True}


# ---------------------------------------------------------------------------
# tax_basis: exact names only.
# ---------------------------------------------------------------------------

def _variants(name: str) -> list[str]:
    zw = "\u200b"
    return [
        name.upper(), name.title(), name.swapcase(), name.capitalize(),
        f" {name}", f"{name} ", f"{name}\t", f"\n{name}", f"{name}\u00a0",
        f"{name}{zw}", f"{zw}{name}", name.replace("_", "-"), name.replace("_", " "),
        name.replace("_", ""), f"{name}s", name[:-1],
        name.replace("s", "\u0455", 1), name.replace("a", "\u0430", 1), name.replace("o", "\u03bf", 1),
        "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in name),
        unicodedata.normalize("NFKD", name) + "\u0301",
    ]


TAX_BASIS_VARIANTS = sorted({v for name in TAX_BASES for v in _variants(name)} - set(TAX_BASES))


@pytest.mark.parametrize("basis", TAX_BASIS_VARIANTS, ids=repr)
def test_tax_basis_variants_are_unverifiable(basis):
    result = MoneyGuard(amount_format="decimal").verify(checkout(tax_basis=basis))
    assert result.status == TrustStatus.UNVERIFIABLE, basis


@given(st.text(max_size=60).filter(lambda s: s not in TAX_BASES))
@settings(max_examples=300, deadline=None)
def test_any_other_tax_basis_text_is_unverifiable(basis):
    assert MoneyGuard(amount_format="decimal").verify(checkout(tax_basis=basis)).status == TrustStatus.UNVERIFIABLE


@given(st.sampled_from(TAX_BASES).flatmap(lambda name: st.sampled_from(_variants(name))))
@settings(max_examples=200, deadline=None)
def test_generated_tax_basis_variants_are_unverifiable(basis):
    if basis not in TAX_BASES:
        assert MoneyGuard(amount_format="decimal").verify(checkout(tax_basis=basis)).status == TrustStatus.UNVERIFIABLE


# ---------------------------------------------------------------------------
# Property tests: an independent integer oracle, then one minor unit off.
# Each runs in both amount formats (#77): "decimal", the format before 0.7.0,
# and "minor", the signed integer minor units UCP defines, and in every
# rounding mode.
# ---------------------------------------------------------------------------

currencies = st.sampled_from(sorted(CURRENCIES))
rates = st.integers(0, 6).flatmap(lambda places: st.tuples(st.integers(0, 10**places), st.just(places)))
off_by_one = st.sampled_from([-1, 1])
formats = st.sampled_from(["decimal", "minor"])
modes = st.sampled_from(ROUNDING_MODES)


def rounded(numerator: int, denominator: int, mode: str) -> int:
    """numerator / denominator (both 0 or more) rounded by mode, in integers only."""
    q, r = divmod(numerator, denominator)
    if mode == "half_up":
        return q + (1 if 2 * r >= denominator else 0)
    if mode == "half_even":
        return q + (1 if 2 * r > denominator or (2 * r == denominator and q % 2) else 0)
    if mode == "up":
        return q + (1 if r else 0)
    return q


def _totals(fmt, currency, units, **parts):
    """Totals in either format, from non-negative magnitudes in minor units.

    The minor format writes discounts negative, as UCP does, and declares
    its version; the decimal format writes every amount positive, as text.
    """
    if fmt == "decimal":
        totals = [{"type": t, "amount": money(v, units)} for t, v in parts.items()]
        return {"currency": currency, "totals": totals}
    totals = [{"type": t, "amount": -v if t in ("discount", "items_discount") else v} for t, v in parts.items()]
    return {"ucp": {"version": "2026-08-25"}, "currency": currency, "totals": totals}


def _amount(fmt, value, units):
    return money(value, units) if fmt == "decimal" else value


def _guard(fmt, mode):
    return MoneyGuard(amount_format=fmt, rounding_mode=mode)


@given(formats, modes, currencies, st.integers(0, 10**9), rates, off_by_one)
@settings(max_examples=400, deadline=None)
def test_tax_property(fmt, mode, currency, subtotal, rate, delta):
    units = CURRENCIES[currency]
    numerator, places = rate
    tax = rounded(subtotal * numerator, 10**places, mode)
    co = _totals(fmt, currency, units, subtotal=subtotal, tax=tax, total=subtotal + tax)
    co["tax_rate"] = rate_text(numerator, places)
    assert _guard(fmt, mode).verify(co).status == TrustStatus.VERIFIED

    if tax + delta >= 0:
        wrong = _totals(fmt, currency, units, subtotal=subtotal, tax=tax + delta, total=subtotal + tax + delta)
        wrong["tax_rate"] = co["tax_rate"]
        assert _guard(fmt, mode).verify(wrong).status == TrustStatus.FAILED


@given(formats, modes, currencies, st.integers(0, 10**9), rates, rates, st.sampled_from(TAX_BASES[1:]), off_by_one)
@settings(max_examples=300, deadline=None)
def test_tax_on_a_named_base_property(fmt, mode, currency, subtotal, d_rate, t_rate, basis, delta):
    units = CURRENCIES[currency]
    discount = rounded(subtotal * d_rate[0], 10 ** d_rate[1], mode)
    base = subtotal - discount
    tax = rounded(base * t_rate[0], 10 ** t_rate[1], mode)
    extra = {"discount_rate": rate_text(*d_rate), "tax_rate": rate_text(*t_rate), "tax_basis": basis}
    # UCP has no zero discount entry: a discount of 0 is left out.
    parts = {"discount": discount} if discount or fmt == "decimal" else {}

    co = _totals(fmt, currency, units, subtotal=subtotal, **parts, tax=tax, total=base + tax)
    co.update(extra)
    assert _guard(fmt, mode).verify(co).status == TrustStatus.VERIFIED

    if tax + delta >= 0:
        wrong = _totals(fmt, currency, units, subtotal=subtotal, **parts, tax=tax + delta, total=base + tax + delta)
        wrong.update(extra)
        assert _guard(fmt, mode).verify(wrong).status == TrustStatus.FAILED


@given(formats, modes, currencies, st.integers(0, 10**9), rates, off_by_one)
@settings(max_examples=400, deadline=None)
def test_discount_property(fmt, mode, currency, subtotal, rate, delta):
    units = CURRENCIES[currency]
    discount = rounded(subtotal * rate[0], 10 ** rate[1], mode)
    # UCP has no zero discount entry: a discount of 0 is left out.
    parts = {} if fmt == "minor" and discount == 0 else {"discount": discount}
    co = _totals(fmt, currency, units, subtotal=subtotal, **parts, total=subtotal - discount)
    co["discount_rate"] = rate_text(*rate)
    assert _guard(fmt, mode).verify(co).status == TrustStatus.VERIFIED

    if discount + delta >= (1 if fmt == "minor" else 0):
        wrong = _totals(fmt, currency, units, subtotal=subtotal, discount=discount + delta,
                        total=subtotal - discount - delta)
        wrong["discount_rate"] = co["discount_rate"]
        assert _guard(fmt, mode).verify(wrong).status == TrustStatus.FAILED


@given(formats, modes, currencies, st.integers(1, 10**9), st.lists(rates, min_size=2, max_size=4))
@settings(max_examples=300, deadline=None)
def test_tax_lines_property(fmt, mode, currency, subtotal, line_rates):
    units = CURRENCIES[currency]
    amounts = [rounded(subtotal * n, 10**p, mode) for n, p in line_rates]
    lines = [{"rate": rate_text(n, p), "amount": _amount(fmt, a, units)}
             for (n, p), a in zip(line_rates, amounts, strict=True)]
    tax = sum(amounts)
    co = _totals(fmt, currency, units, subtotal=subtotal, tax=tax, total=subtotal + tax)
    co["tax_lines"] = lines
    assert _guard(fmt, mode).verify(co).status == TrustStatus.VERIFIED

    # Move one minor unit between two lines: the sum still matches, the rates do not.
    if amounts[1] >= 1:
        shifted = copy.deepcopy(co)
        shifted["tax_lines"][0]["amount"] = _amount(fmt, amounts[0] + 1, units)
        shifted["tax_lines"][1]["amount"] = _amount(fmt, amounts[1] - 1, units)
        assert _guard(fmt, mode).verify(shifted).status == TrustStatus.FAILED


@given(formats, currencies, st.integers(0, 10**9), st.lists(st.integers(0, 10**7), min_size=1, max_size=5),
       st.sampled_from([("fee", "fees"), ("fulfillment", "shipping")]), off_by_one)
@settings(max_examples=300, deadline=None)
def test_itemised_property(fmt, currency, subtotal, items, component, delta):
    units = CURRENCIES[currency]
    total_type, field = component
    amount = sum(items)
    listing = [{"amount": _amount(fmt, a, units)} for a in items]

    co = _totals(fmt, currency, units, subtotal=subtotal, **{total_type: amount}, total=subtotal + amount)
    co[field] = listing
    assert MoneyGuard(amount_format=fmt).verify(co).status == TrustStatus.VERIFIED

    if amount + delta >= 0:
        wrong = _totals(fmt, currency, units, subtotal=subtotal, **{total_type: amount + delta},
                        total=subtotal + amount + delta)
        wrong[field] = listing
        assert MoneyGuard(amount_format=fmt).verify(wrong).status == TrustStatus.FAILED


@given(modes, currencies, st.lists(st.tuples(st.integers(0, 10**7), st.integers(1, 50)), min_size=1, max_size=5),
       off_by_one)
@settings(max_examples=300, deadline=None)
def test_line_items_property(mode, currency, lines, delta):
    units = CURRENCIES[currency]
    # Prices carry one digit more than the currency, so each line rounds.
    items = [{"id": f"li-{i}", "quantity": q, "price": float(money(p, units + 1))} for i, (p, q) in enumerate(lines)]
    subtotal = sum(rounded(p * q, 10, mode) for p, q in lines)

    def build(sub):
        amount = float(money(sub, units))
        return {
            "currency": currency,
            "status": "incomplete",
            "line_items": items,
            "totals": [{"type": "subtotal", "amount": amount}, {"type": "total", "amount": amount}],
        }

    verifier = UCPVerifier(amount_format="decimal", rounding_mode=mode)
    assert verifier.verify_checkout(build(subtotal)).status == TrustStatus.VERIFIED
    if subtotal + delta >= 0:
        assert verifier.verify_checkout(build(subtotal + delta)).status == TrustStatus.FAILED


@given(modes, currencies,
       st.lists(st.tuples(st.integers(0, 10**7), st.integers(1, 10**4), st.integers(0, 4)), min_size=1, max_size=5),
       off_by_one)
@settings(max_examples=300, deadline=None)
def test_minor_line_items_property(mode, currency, lines, delta):
    """price x quantity x 10^-scale, rounded once per line (UCP Checkout, "Pricing a line")."""
    items = [
        {"id": f"li-{i}", "quantity": q,
         "item": {"id": f"v-{i}", "price": p,
                  **({"quantity_unit": {"unit": "KGM", "scale": scale, "display_text": "kg"}} if scale else {})}}
        for i, (p, q, scale) in enumerate(lines)
    ]
    subtotal = sum(rounded(p * q, 10**scale, mode) for p, q, scale in lines)

    def build(sub):
        return {"ucp": {"version": "2026-08-25"}, "currency": currency, "status": "incomplete",
                "line_items": items, "totals": [{"type": "subtotal", "amount": sub}, {"type": "total", "amount": sub}]}

    verifier = UCPVerifier(rounding_mode=mode)
    assert verifier.verify_checkout(build(subtotal)).status == TrustStatus.VERIFIED
    if subtotal + delta >= 0:
        assert verifier.verify_checkout(build(subtotal + delta)).status == TrustStatus.FAILED


_DROP = object()
# A required field removed or replaced: line_items (the subtotal's basis) and
# ucp.version (what the amounts are read against). The verdicts are UCP's
# requirements, so a checkout that verifies with the field never verifies
# without it.
REQUIRED_FIELD_VARIANTS = [
    ("line_items", _DROP, TrustStatus.FAILED), ("line_items", None, TrustStatus.FAILED),
    ("line_items", {}, TrustStatus.FAILED), ("line_items", "li-0", TrustStatus.FAILED),
    ("ucp", _DROP, TrustStatus.UNVERIFIABLE), ("ucp", None, TrustStatus.UNVERIFIABLE),
    ("ucp", {}, TrustStatus.UNVERIFIABLE), ("ucp", {"status": "success"}, TrustStatus.UNVERIFIABLE),
    ("ucp", {"version": None}, TrustStatus.UNVERIFIABLE), ("ucp", "2026-08-25", TrustStatus.FAILED),
]


@given(modes, currencies,
       st.lists(st.tuples(st.integers(0, 10**7), st.integers(1, 10**4), st.integers(0, 4)), min_size=1, max_size=5),
       st.sampled_from(REQUIRED_FIELD_VARIANTS), st.integers(0, 10**9))
@settings(max_examples=300, deadline=None)
def test_minor_required_fields_property(mode, currency, lines, variant, other_subtotal):
    """A minor checkout without line_items, or without ucp.version, never verifies,
    whatever its subtotal: the line items' own or any other."""
    items = [
        {"id": f"li-{i}", "quantity": q,
         "item": {"id": f"v-{i}", "price": p,
                  **({"quantity_unit": {"unit": "KGM", "scale": scale, "display_text": "kg"}} if scale else {})}}
        for i, (p, q, scale) in enumerate(lines)
    ]
    verifier = UCPVerifier(rounding_mode=mode)
    field, value, status = variant
    own_subtotal = sum(rounded(p * q, 10**scale, mode) for p, q, scale in lines)
    for sub in (own_subtotal, other_subtotal):
        co = {"ucp": {"version": "2026-08-25"}, "currency": currency, "status": "incomplete",
              "line_items": items, "totals": [{"type": "subtotal", "amount": sub}, {"type": "total", "amount": sub}]}
        if sub == own_subtotal:
            assert verifier.verify_checkout(co).status == TrustStatus.VERIFIED
        if value is _DROP:
            del co[field]
        else:
            co[field] = value
        # Without a version the guards read no amount, so the subtotal does
        # not change the verdict.
        result = verifier.verify_checkout(co)
        assert result.status == status
        # Each guard's own verdict, so no other guard can stand in for it.
        guards = {g.guard_name: g.status for g in result.guards}
        assert guards["Line Items Guard"] == status
        if field == "ucp":
            assert guards["Money Guard"] == status


# Every well-known type whose sign UCP fixes ("Well-Known Types"), with the
# sign its amount must have.
SIGNED_TYPES = [("discount", -1), ("items_discount", -1), ("fulfillment", 1), ("tax", 1), ("fee", 1)]


@given(st.sampled_from(SIGNED_TYPES), st.integers(1, 10**9), st.integers(0, 10**9), st.booleans())
@settings(max_examples=400, deadline=None)
def test_a_wrong_sign_is_failed_never_repaired(signed, magnitude, subtotal, total_follows):
    """An amount of the wrong sign (a positive discount, as UCP 2026-01 wrote
    it, or a negative tax) is FAILED, whether the total adds it as written or
    as UCP would have it, and whatever its basis."""
    total_type, sign = signed
    wrong = -sign * magnitude
    total = subtotal + (wrong if total_follows else -wrong)
    co = {
        "ucp": {"version": "2026-08-25"}, "currency": "USD",
        "totals": [{"type": "subtotal", "amount": subtotal}, {"type": total_type, "amount": wrong},
                   {"type": "total", "amount": total}],
        "discount_rate": "0.1", "tax_rate": "0.1",
        "discounts": {"applied": [{"amount": magnitude}]},
    }
    # Each type gets only its own basis, and the verdict must be the sign's.
    if total_type == "fulfillment":
        co["shipping"] = [{"amount": magnitude}]
    if total_type == "fee":
        co["fees"] = [{"amount": magnitude}]
    result = MoneyGuard().verify(co)
    assert result.status == TrustStatus.FAILED
    assert f"{total_type} {'must be negative' if sign < 0 else 'cannot be negative'}" in result.error, result.error


@given(st.one_of(
    st.integers(min_value=2**53), st.integers(max_value=-(2**53)),
    st.floats(allow_nan=True, allow_infinity=True).filter(lambda f: not (f == f and abs(f) < 2**53 and f.is_integer())),
    st.booleans(), st.none(), st.text(max_size=12), st.integers(0, 10**6).map(str),
    st.lists(st.integers(), max_size=2), st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
))
@settings(max_examples=400, deadline=None)
def test_a_minor_amount_that_is_not_a_safe_integer_is_failed(value):
    """Integers within +-(2^53 - 1) only (Overview, "Integer range and
    ingestion"): no text, fraction, bool, NaN, infinity or larger number."""
    for slot in range(3):
        totals = [{"type": "subtotal", "amount": 100}, {"type": "tax", "amount": 0}, {"type": "total", "amount": 100}]
        totals[slot]["amount"] = value
        co = {"ucp": {"version": "2026-08-25"}, "currency": "USD", "totals": totals}
        assert MoneyGuard().verify(co).status == TrustStatus.FAILED, (slot, value)


@given(st.integers(0, 2**53 - 1), st.sampled_from([int, float]))
@settings(max_examples=300, deadline=None)
def test_a_safe_integer_is_read_exactly(value, as_json):
    """An integer, or a float with an integral value, up to 2^53 - 1."""
    totals = [{"type": "subtotal", "amount": as_json(value)}, {"type": "total", "amount": value}]
    checkout = {"ucp": {"version": "2026-08-25"}, "currency": "USD", "totals": totals}
    assert MoneyGuard().verify(checkout).status == TrustStatus.VERIFIED


@given(st.one_of(
    st.text(max_size=20), st.booleans(), st.lists(st.integers(), max_size=2),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
    st.decimals(allow_nan=False, allow_infinity=False).filter(lambda d: d < 0 or d > 1).map(str),
))
@settings(max_examples=300, deadline=None)
def test_a_rate_that_is_not_0_to_1_never_verifies(rate):
    result = MoneyGuard(amount_format="decimal").verify(checkout(tax_rate=rate))
    if result.status == TrustStatus.VERIFIED:
        # Only text that reads as exactly 0.0825 may verify.
        assert Decimal(rate) == Decimal("0.0825")
