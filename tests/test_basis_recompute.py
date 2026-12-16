"""GHSA-g77m: every amount is worked out again from its basis.

A basis field that is present proves nothing by itself: the tax must equal
rate × base, the discount rate × subtotal, the fees and shipping their
itemised amounts, the subtotal its line items. The per-case verdicts shared
with the Express middleware are in tests/fixtures/basis_parity.json; this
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
        result = UCPVerifier().verify_checkout(checkout(tax="8.00", total="108.00"))
        assert result.status == TrustStatus.FAILED
        assert "8.25" in result.error

    def test_tax_0_01_fails(self):
        assert UCPVerifier().verify_checkout(checkout(tax="0.01", total="100.01")).status == TrustStatus.FAILED

    def test_tax_rate_yes_is_unverifiable(self):
        result = UCPVerifier().verify_checkout(checkout(tax_rate="yes"))
        assert result.status == TrustStatus.UNVERIFIABLE

    def test_discount_50_at_10_percent_fails(self):
        co = checkout(tax="0", total="50.00", discount_rate=0.10)
        co["totals"].insert(1, {"type": "discount", "amount": 50.00})
        co["tax_basis"] = "subtotal_after_discount"
        assert UCPVerifier().verify_checkout(co).status == TrustStatus.FAILED

    def test_line_items_100_subtotal_110_fails(self):
        co = checkout(subtotal="110.00", tax="9.08", total="119.08")
        co["line_items"] = [{"id": "a", "quantity": 1, "price": 100.00}]
        result = UCPVerifier().verify_checkout(co)
        assert result.status == TrustStatus.FAILED
        line_items = next(g for g in result.guards if g.guard_name == "Line Items Guard")
        assert line_items.status == TrustStatus.FAILED
        money_guard = next(g for g in result.guards if g.guard_name == "Money Guard")
        assert money_guard.verified is True

    def test_correct_checkout_verifies(self):
        result = UCPVerifier().verify_checkout(checkout())
        assert result.status == TrustStatus.VERIFIED
        assert [g.guard_name for g in result.guards] == [
            "Money Guard", "State Guard", "Structure Guard", "Line Items Guard"]

    def test_discount_and_tax_without_tax_basis_is_unverifiable(self):
        co = checkout(tax="7.43", total="97.43", discount_rate=0.10)
        co["totals"].insert(1, {"type": "discount", "amount": 10.00})
        assert UCPVerifier().verify_checkout(co).status == TrustStatus.UNVERIFIABLE
        co["tax_basis"] = "subtotal_after_discount"
        assert UCPVerifier().verify_checkout(co).status == TrustStatus.VERIFIED

    @pytest.mark.parametrize(("currency", "subtotal", "tax", "total", "ok"), [
        ("JPY", "1000", "83", "1083", True),
        ("JPY", "1000", "82", "1082", False),
        ("KWD", "10.005", "0.825", "10.830", True),
        ("KWD", "10.005", "0.826", "10.831", False),
    ])
    def test_minor_units(self, currency, subtotal, tax, total, ok):
        result = UCPVerifier().verify_checkout(checkout(currency, subtotal, tax, total))
        assert result.status == (TrustStatus.VERIFIED if ok else TrustStatus.FAILED)


class TestStateDoesNotChangeTheVerdict:
    def test_a_verifier_reused_after_a_pass_still_refuses(self):
        verifier = UCPVerifier()
        guard = MoneyGuard()
        for _ in range(3):
            assert verifier.verify_checkout(checkout()).verified is True
            assert verifier.verify_checkout(checkout(tax="8.00", total="108.00")).verified is False
            assert guard.verify(checkout(tax="8.00", total="108.00")).verified is False

    def test_the_checkout_is_not_modified(self):
        co = checkout(tax="8.00", total="108.00")
        before = copy.deepcopy(co)
        UCPVerifier().verify_checkout(co)
        assert co == before

    def test_verify_totals_only_also_recomputes(self):
        result = UCPVerifier().verify_totals_only(checkout(tax="8.00", total="108.00"))
        assert result.status == TrustStatus.FAILED


class TestAttestation:
    def guard(self):
        return AttestationGuard(secret_key=secrets.token_hex(32), allow_insecure=True)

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
                        middleware=[Middleware(QWEDUCPMiddleware)])
        return TestClient(app)

    def test_wrong_tax_is_blocked(self):
        resp = self.client().post("/checkout", json=checkout(tax="8.00", total="108.00"))
        assert resp.status_code == 422
        assert resp.headers["X-QWED-Verified"] == "false"

    def test_line_items_run_once(self):
        result = QWEDUCPMiddleware(_handler)._verify_checkout(checkout())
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
    result = MoneyGuard().verify(checkout(tax_basis=basis))
    assert result.status == TrustStatus.UNVERIFIABLE, basis


@given(st.text(max_size=60).filter(lambda s: s not in TAX_BASES))
@settings(max_examples=300, deadline=None)
def test_any_other_tax_basis_text_is_unverifiable(basis):
    assert MoneyGuard().verify(checkout(tax_basis=basis)).status == TrustStatus.UNVERIFIABLE


@given(st.sampled_from(TAX_BASES).flatmap(lambda name: st.sampled_from(_variants(name))))
@settings(max_examples=200, deadline=None)
def test_generated_tax_basis_variants_are_unverifiable(basis):
    if basis not in TAX_BASES:
        assert MoneyGuard().verify(checkout(tax_basis=basis)).status == TrustStatus.UNVERIFIABLE


# ---------------------------------------------------------------------------
# Property tests: an independent integer oracle, then one minor unit off.
# ---------------------------------------------------------------------------

currencies = st.sampled_from(sorted(CURRENCIES))
rates = st.integers(0, 6).flatmap(lambda places: st.tuples(st.integers(0, 10**places), st.just(places)))
off_by_one = st.sampled_from([-1, 1])


def _totals(currency, units, **parts):
    totals = [{"type": t, "amount": money(v, units)} for t, v in parts.items()]
    return {"currency": currency, "totals": totals}


@given(currencies, st.integers(0, 10**9), rates, off_by_one)
@settings(max_examples=400, deadline=None)
def test_tax_property(currency, subtotal, rate, delta):
    units = CURRENCIES[currency]
    numerator, places = rate
    tax = half_up(subtotal * numerator, 10**places)
    co = _totals(currency, units, subtotal=subtotal, tax=tax, total=subtotal + tax)
    co["tax_rate"] = rate_text(numerator, places)
    assert MoneyGuard().verify(co).status == TrustStatus.VERIFIED

    wrong = _totals(currency, units, subtotal=subtotal, tax=tax + delta, total=subtotal + tax + delta)
    wrong["tax_rate"] = co["tax_rate"]
    assert MoneyGuard().verify(wrong).status == TrustStatus.FAILED


@given(currencies, st.integers(0, 10**9), rates, rates, st.sampled_from(TAX_BASES[1:]), off_by_one)
@settings(max_examples=300, deadline=None)
def test_tax_on_a_named_base_property(currency, subtotal, d_rate, t_rate, basis, delta):
    units = CURRENCIES[currency]
    discount = half_up(subtotal * d_rate[0], 10 ** d_rate[1])
    base = subtotal - discount
    tax = half_up(base * t_rate[0], 10 ** t_rate[1])
    extra = {"discount_rate": rate_text(*d_rate), "tax_rate": rate_text(*t_rate), "tax_basis": basis}

    co = _totals(currency, units, subtotal=subtotal, discount=discount, tax=tax, total=base + tax)
    co.update(extra)
    assert MoneyGuard().verify(co).status == TrustStatus.VERIFIED

    wrong = _totals(currency, units, subtotal=subtotal, discount=discount, tax=tax + delta, total=base + tax + delta)
    wrong.update(extra)
    assert MoneyGuard().verify(wrong).status == TrustStatus.FAILED


@given(currencies, st.integers(0, 10**9), rates, off_by_one)
@settings(max_examples=400, deadline=None)
def test_discount_property(currency, subtotal, rate, delta):
    units = CURRENCIES[currency]
    discount = half_up(subtotal * rate[0], 10 ** rate[1])
    co = _totals(currency, units, subtotal=subtotal, discount=discount, total=subtotal - discount)
    co["discount_rate"] = rate_text(*rate)
    assert MoneyGuard().verify(co).status == TrustStatus.VERIFIED

    wrong = _totals(currency, units, subtotal=subtotal, discount=discount + delta, total=subtotal - discount - delta)
    wrong["discount_rate"] = co["discount_rate"]
    assert MoneyGuard().verify(wrong).status == TrustStatus.FAILED


@given(currencies, st.integers(1, 10**9), st.lists(rates, min_size=2, max_size=4))
@settings(max_examples=300, deadline=None)
def test_tax_lines_property(currency, subtotal, line_rates):
    units = CURRENCIES[currency]
    amounts = [half_up(subtotal * n, 10**p) for n, p in line_rates]
    lines = [{"rate": rate_text(n, p), "amount": money(a, units)} for (n, p), a in zip(line_rates, amounts, strict=True)]
    tax = sum(amounts)
    co = _totals(currency, units, subtotal=subtotal, tax=tax, total=subtotal + tax)
    co["tax_lines"] = lines
    assert MoneyGuard().verify(co).status == TrustStatus.VERIFIED

    # Move one minor unit between two lines: the sum still matches, the rates do not.
    shifted = copy.deepcopy(co)
    shifted["tax_lines"][0]["amount"] = money(amounts[0] + 1, units)
    shifted["tax_lines"][1]["amount"] = money(amounts[1] - 1, units)
    assert MoneyGuard().verify(shifted).status == TrustStatus.FAILED


@given(currencies, st.integers(0, 10**9), st.lists(st.integers(0, 10**7), min_size=1, max_size=5),
       st.sampled_from([("fee", "fees"), ("fulfillment", "shipping")]), off_by_one)
@settings(max_examples=300, deadline=None)
def test_itemised_property(currency, subtotal, items, component, delta):
    units = CURRENCIES[currency]
    total_type, field = component
    amount = sum(items)
    listing = [{"amount": money(a, units)} for a in items]

    co = _totals(currency, units, subtotal=subtotal, **{total_type: amount}, total=subtotal + amount)
    co[field] = listing
    assert MoneyGuard().verify(co).status == TrustStatus.VERIFIED

    wrong = _totals(currency, units, subtotal=subtotal, **{total_type: amount + delta}, total=subtotal + amount + delta)
    wrong[field] = listing
    assert MoneyGuard().verify(wrong).status == TrustStatus.FAILED


@given(currencies, st.lists(st.tuples(st.integers(0, 10**7), st.integers(1, 50)), min_size=1, max_size=5), off_by_one)
@settings(max_examples=300, deadline=None)
def test_line_items_property(currency, lines, delta):
    units = CURRENCIES[currency]
    # Prices carry one digit more than the currency, so each line rounds.
    items = [{"id": f"li-{i}", "quantity": q, "price": float(money(p, units + 1))} for i, (p, q) in enumerate(lines)]
    subtotal = sum(half_up(p * q, 10) for p, q in lines)

    def build(sub):
        amount = float(money(sub, units))
        return {
            "currency": currency,
            "status": "incomplete",
            "line_items": items,
            "totals": [{"type": "subtotal", "amount": amount}, {"type": "total", "amount": amount}],
        }

    assert UCPVerifier().verify_checkout(build(subtotal)).status == TrustStatus.VERIFIED
    if subtotal + delta >= 0:
        assert UCPVerifier().verify_checkout(build(subtotal + delta)).status == TrustStatus.FAILED


@given(st.one_of(
    st.text(max_size=20), st.booleans(), st.lists(st.integers(), max_size=2),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
    st.decimals(allow_nan=False, allow_infinity=False).filter(lambda d: d < 0 or d > 1).map(str),
))
@settings(max_examples=300, deadline=None)
def test_a_rate_that_is_not_0_to_1_never_verifies(rate):
    result = MoneyGuard().verify(checkout(tax_rate=rate))
    if result.status == TrustStatus.VERIFIED:
        # Only text that reads as exactly 0.0825 may verify.
        assert Decimal(rate) == Decimal("0.0825")
