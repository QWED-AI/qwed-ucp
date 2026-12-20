"""Checkouts as UCP 2026-08-25 defines them (#77).

The per-case verdicts shared with the Express middleware, cases A to J of
#77 and the specification's own examples among them, are in
tests/fixtures/basis_parity*.json, and the property tests in
tests/test_basis_recompute.py. This file covers the reading context:
the options, what results and tokens record, and the parts that run only in
Python (the full pipeline, the Structure Guard, the FastAPI middleware and the
attestation).
"""

import dataclasses
import json
import time
import uuid
from decimal import Decimal

import jwt
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import qwed_ucp
from qwed_ucp import (
    AttestationGuard,
    LineItemsGuard,
    MoneyGuard,
    ReadingContext,
    SchemaGuard,
    StateGuard,
    TrustStatus,
    UCPVerifier,
)
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware, create_verification_dependency

SECRET = "x" * 64

# Case A of #77: the shape the specification's examples have.
SPEC_CHECKOUT = {
    "ucp": {"version": "2026-08-25"},
    "id": "chk_1",
    "status": "ready_for_complete",
    "currency": "USD",
    "tax_rate": 0.0825,
    "line_items": [{"id": "li_1", "item": {"id": "var_1", "title": "Item", "price": 5000}, "quantity": 2,
                    "totals": [{"type": "subtotal", "amount": 10000}, {"type": "total", "amount": 10000}]}],
    "totals": [
        {"type": "subtotal", "amount": 10000},
        {"type": "tax", "amount": 825},
        {"type": "total", "amount": 10825},
    ],
}

# The same checkout in the decimal format qwed-ucp read before 0.7.0.
DECIMAL_CHECKOUT = {
    "id": "chk_1",
    "status": "ready_for_complete",
    "currency": "USD",
    "tax_rate": 0.0825,
    "line_items": [{"id": "li_1", "quantity": 2, "price": 50.00}],
    "totals": [
        {"type": "subtotal", "amount": 100.00},
        {"type": "tax", "amount": 8.25},
        {"type": "total", "amount": 108.25},
    ],
}

GUARDS = [MoneyGuard, LineItemsGuard, StateGuard, UCPVerifier]


class TestTheContextOptions:
    def test_the_default_is_minor_units_of_ucp_2026_08_25_rounded_half_up(self):
        assert ReadingContext().as_dict() == {
            "amount_format": "minor",
            "spec_version": "2026-08-25",
            "rounding_mode": "half_up",
            "qwed_ucp_version": qwed_ucp.__version__,
        }

    def test_the_decimal_format_follows_no_ucp_version(self):
        assert ReadingContext(amount_format="decimal").as_dict()["spec_version"] is None

    @pytest.mark.parametrize("guard", GUARDS)
    @pytest.mark.parametrize("option, value", [
        ("amount_format", "Minor"), ("amount_format", "minor "), ("amount_format", "cents"),
        ("amount_format", "auto"), ("amount_format", ""), ("amount_format", 1),
        ("spec_version", "2026-01-23"), ("spec_version", "2026-01-11"), ("spec_version", "latest"),
        ("spec_version", "2026-08-25\n"), ("spec_version", "\uff12\uff10\uff12\uff16-08-25"),
        ("rounding_mode", "HALF_UP"), ("rounding_mode", "half-up"), ("rounding_mode", "ROUND_HALF_UP"),
        ("rounding_mode", "floor"), ("rounding_mode", "ceil"), ("rounding_mode", True),
    ])
    def test_an_unknown_option_value_raises(self, guard, option, value):
        with pytest.raises(ValueError):
            guard(**{option: value})

    def test_a_context_and_options_together_raise(self):
        with pytest.raises(ValueError):
            MoneyGuard(ReadingContext(), amount_format="decimal")

    def test_a_context_must_be_a_reading_context(self):
        with pytest.raises(TypeError):
            MoneyGuard({"amount_format": "decimal"})

    def test_the_verifier_gives_its_guards_its_context(self):
        verifier = UCPVerifier(amount_format="decimal", rounding_mode="half_even")
        for guard in (verifier.money_guard, verifier.state_guard, verifier.schema_guard, verifier.line_items_guard):
            assert guard.context is verifier.context


class TestResultsRecordTheContext:
    def test_the_verifier_result(self):
        result = UCPVerifier().verify_checkout(SPEC_CHECKOUT)
        assert result.status == TrustStatus.VERIFIED
        assert result.context == ReadingContext().as_dict()
        for guard in result.guards:
            assert guard.details["context"] == result.context

    def test_a_refusal_records_it_too(self):
        result = UCPVerifier(rounding_mode="down").verify_checkout({**SPEC_CHECKOUT, "ucp": {"version": "2026-01-23"}})
        assert result.status == TrustStatus.UNVERIFIABLE
        assert result.context["rounding_mode"] == "down"
        assert result.guards[0].details["context"]["rounding_mode"] == "down"


class TestTheFormatIsNeverGuessed:
    def test_a_ucp_checkout_verifies_by_default(self):
        assert UCPVerifier().verify_checkout(SPEC_CHECKOUT).status == TrustStatus.VERIFIED

    def test_a_decimal_checkout_does_not_verify_by_default(self):
        result = UCPVerifier().verify_checkout(DECIMAL_CHECKOUT)
        assert result.status == TrustStatus.FAILED

    def test_a_decimal_checkout_verifies_when_the_format_is_named(self):
        assert UCPVerifier(amount_format="decimal").verify_checkout(DECIMAL_CHECKOUT).status == TrustStatus.VERIFIED

    def test_a_ucp_checkout_is_not_read_as_decimals(self):
        result = UCPVerifier(amount_format="decimal").verify_checkout(SPEC_CHECKOUT)
        assert result.status != TrustStatus.VERIFIED
        assert "follow no UCP version" in result.guards[0].error


class TestStructureGuard:
    @pytest.mark.parametrize("status", [
        "incomplete", "requires_escalation", "ready_for_complete", "complete_in_progress", "completed", "canceled",
    ])
    def test_the_ucp_statuses_are_valid(self, status):
        assert SchemaGuard().verify({**SPEC_CHECKOUT, "status": status}).verified

    @pytest.mark.parametrize("status", ["cancelled", "failed", "Completed"])
    def test_other_statuses_are_not(self, status):
        assert not SchemaGuard().verify({**SPEC_CHECKOUT, "status": status}).verified

    @pytest.mark.parametrize(("amount_format", "status", "valid"), [
        ("minor", "canceled", True), ("minor", "cancelled", False), ("minor", "failed", False),
        ("decimal", "cancelled", True), ("decimal", "canceled", False),
    ])
    def test_the_fallback_without_jsonschema_takes_the_status_list_of_the_format(
            self, monkeypatch, amount_format, status, valid):
        monkeypatch.setattr("qwed_ucp.guards.schema.HAS_JSONSCHEMA", False)
        result = SchemaGuard(amount_format=amount_format).verify({**SPEC_CHECKOUT, "status": status})
        assert result.details["validation_method"] == "manual"
        assert result.details["context"]["amount_format"] == amount_format
        assert result.verified is valid

    @pytest.mark.parametrize("amount", [100.5, "100", True, None, 2**53])
    def test_an_amount_must_be_a_safe_integer(self, amount):
        totals = [{"type": "subtotal", "amount": amount}, {"type": "total", "amount": 100}]
        assert not SchemaGuard().verify({**SPEC_CHECKOUT, "totals": totals}).verified

    def test_a_negative_discount_and_a_business_defined_type_are_valid(self):
        totals = [{"type": "subtotal", "amount": 10000}, {"type": "discount", "amount": -1000},
                  {"type": "service_charge", "display_text": "Service", "amount": 200},
                  {"type": "total", "amount": 9200}]
        assert SchemaGuard().verify({**SPEC_CHECKOUT, "totals": totals}).verified

    @pytest.mark.parametrize("line", [
        {"id": "li", "quantity": 0, "item": {"price": 100}},
        {"id": "li", "quantity": 1.5, "item": {"price": 100}},
        {"id": "li", "quantity": 1, "item": {"price": -1}},
        {"id": "li", "quantity": 1, "item": {"price": "100"}},
    ])
    def test_line_quantity_and_price(self, line):
        assert not SchemaGuard().verify({**SPEC_CHECKOUT, "line_items": [line]}).verified

    def test_the_decimal_format_keeps_the_old_schema(self):
        assert SchemaGuard(amount_format="decimal").verify(DECIMAL_CHECKOUT).verified
        assert not SchemaGuard(amount_format="decimal").verify({**DECIMAL_CHECKOUT, "status": "canceled"}).verified


def _app(**options):
    async def handler(request):
        return JSONResponse({"handler_ran": True})

    return Starlette(routes=[Route("/checkout", handler, methods=["POST"])],
                     middleware=[Middleware(QWEDUCPMiddleware, **options)])


class TestFastAPIMiddleware:
    def test_minor_units_by_default(self):
        client = TestClient(_app())
        assert client.post("/checkout", json=SPEC_CHECKOUT).status_code == 200
        assert client.post("/checkout", json=DECIMAL_CHECKOUT).status_code == 422

    def test_the_decimal_format_when_named(self):
        client = TestClient(_app(amount_format="decimal"))
        assert client.post("/checkout", json=DECIMAL_CHECKOUT).status_code == 200
        assert client.post("/checkout", json=SPEC_CHECKOUT).status_code == 422

    def test_the_advanced_guards_run_only_in_the_decimal_format(self):
        async def app(scope, receive, send):
            pass

        minor = QWEDUCPMiddleware(app)
        assert minor.discount_guard is None
        assert minor.currency_guard is None
        assert minor._verify_checkout(SPEC_CHECKOUT)["context"] == ReadingContext().as_dict()
        decimal = QWEDUCPMiddleware(app, amount_format="decimal")
        assert decimal.discount_guard is not None
        assert decimal.currency_guard is not None

    def test_an_unknown_option_raises(self):
        async def app(scope, receive, send):
            pass

        with pytest.raises(ValueError):
            QWEDUCPMiddleware(app, amount_format="cents")

    def test_the_dependency_takes_the_options_or_a_verifier_not_both(self):
        with pytest.raises(ValueError):
            create_verification_dependency(UCPVerifier(), amount_format="decimal")


def _payload(context, **overrides):
    now = int(time.time())
    payload = {
        "iss": "qwed-ucp-attestation/v3", "jti": str(uuid.uuid4()), "iat": now, "exp": now + 3600,
        "checkout_hash": "sha256:" + "0" * 64, "transaction_attempt_id": "attempt-1", "request_nonce": "nonce-1",
        "verified": True, "status": "VERIFIED", "context": context,
        "verification_context": {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 64},
    }
    payload.update(overrides)
    return payload


class TestAttestationContext:
    def sign(self, guard, checkout):
        return guard.sign_checkout(checkout, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1")

    def check(self, guard, token):
        return guard.verify_attestation(token, expected_transaction_attempt_id="attempt-1",
                                        expected_request_nonce="nonce-1", consume=False)

    def test_a_token_records_the_context_it_was_issued_in(self):
        guard = AttestationGuard(secret_key=SECRET)
        signed = self.sign(guard, SPEC_CHECKOUT)
        assert signed.verified
        claims = jwt.decode(signed.token, SECRET, algorithms=["HS256"], options={"verify_aud": False},
                            issuer="qwed-ucp-attestation/v3")
        assert claims["context"] == ReadingContext().as_dict()
        assert self.check(guard, signed.token).verified

    def test_a_decimal_token_is_refused_by_a_minor_guard_and_back(self):
        decimal = AttestationGuard(secret_key=SECRET, amount_format="decimal")
        minor = AttestationGuard(secret_key=SECRET)
        decimal_token = self.sign(decimal, DECIMAL_CHECKOUT).token
        minor_token = self.sign(minor, SPEC_CHECKOUT).token
        assert self.check(decimal, decimal_token).verified
        assert not self.check(minor, decimal_token).verified
        assert not self.check(decimal, minor_token).verified
        assert "reading context" in self.check(minor, decimal_token).error

    @pytest.mark.parametrize("change", [
        {"amount_format": "decimal"}, {"spec_version": "2026-04-08"}, {"rounding_mode": "half_even"},
        {"rounding_mode": "HALF_UP"}, {"spec_version": None}, {"qwed_ucp_version": None},
        {"qwed_ucp_version": 7},
    ])
    def test_a_token_from_another_context_is_refused(self, change):
        context = {**ReadingContext().as_dict(), **change}
        token = jwt.encode(_payload(context), SECRET, algorithm="HS256")
        assert not self.check(AttestationGuard(secret_key=SECRET), token).verified

    @pytest.mark.parametrize("context", [None, {}, "minor", [], {"amount_format": "minor"}])
    def test_a_token_with_no_context_is_refused(self, context):
        payload = _payload(context)
        if context is None:
            del payload["context"]
        token = jwt.encode(payload, SECRET, algorithm="HS256")
        assert not self.check(AttestationGuard(secret_key=SECRET), token).verified

    def test_a_token_from_another_qwed_ucp_version_reading_the_same_way_verifies(self):
        context = {**ReadingContext().as_dict(), "qwed_ucp_version": "0.7.1"}
        token = jwt.encode(_payload(context), SECRET, algorithm="HS256")
        assert self.check(AttestationGuard(secret_key=SECRET), token).verified

    def test_the_guard_takes_its_verifiers_context(self):
        verifier = UCPVerifier(amount_format="decimal")
        assert AttestationGuard(secret_key=SECRET, verifier=verifier).context is verifier.context

    def test_a_context_other_than_the_verifiers_raises(self):
        with pytest.raises(ValueError):
            AttestationGuard(secret_key=SECRET, verifier=UCPVerifier(amount_format="decimal"), amount_format="minor")


class TestStandaloneHelpers:
    """verify_tax_rate and verify_item take amounts in the guard's format."""

    def test_verify_tax_rate_rounds_to_a_whole_minor_unit(self):
        from decimal import Decimal

        guard = MoneyGuard()
        assert guard.verify_tax_rate(Decimal(999), Decimal(82), Decimal("0.0825"), currency="USD").verified
        assert not guard.verify_tax_rate(Decimal(999), Decimal("82.42"), Decimal("0.0825"), currency="USD").verified
        assert MoneyGuard(rounding_mode="up").verify_tax_rate(Decimal(999), Decimal(83), Decimal("0.0825")).verified
        assert not guard.verify_tax_rate(Decimal(999), Decimal(82), Decimal("0.0825"), currency="XYZ").verified

    def test_verify_item_in_minor_units(self):
        from decimal import Decimal

        assert LineItemsGuard().verify_item(Decimal(2500), 2, Decimal(5000), currency="USD").verified
        assert not LineItemsGuard().verify_item(Decimal(2500), 2, Decimal(50), currency="USD").verified

    @pytest.mark.parametrize("value", [
        Decimal("100.5"), Decimal(2**53), Decimal(-1), Decimal("NaN"), Decimal("Infinity"), Decimal("1E+999999"),
        True, 100.0, "100",
    ], ids=repr)
    def test_minor_helpers_refuse_what_is_not_a_minor_unit_amount(self, value):
        assert not MoneyGuard().verify_tax_rate(value, Decimal(10), Decimal("0.1"), currency="USD").verified
        assert not MoneyGuard().verify_tax_rate(Decimal(100), value, Decimal("0.1"), currency="USD").verified
        assert not LineItemsGuard().verify_item(value, 1, Decimal(100), currency="USD").verified
        assert not LineItemsGuard().verify_item(Decimal(100), 1, value, currency="USD").verified

    @pytest.mark.parametrize("args", [
        (Decimal(2500), 2, Decimal(5000)), (Decimal(2500), 2, Decimal(4999)), (Decimal("0.5"), 2, Decimal(1)),
        (Decimal(2500), 2, Decimal(5000), "XYZ"),
    ], ids=["verified", "failed", "refused", "unknown currency"])
    @pytest.mark.parametrize("amount_format", ["minor", "decimal"])
    def test_every_verify_item_result_records_the_context(self, args, amount_format):
        result = LineItemsGuard(amount_format=amount_format).verify_item(*args)
        assert result.details["context"]["amount_format"] == amount_format

    @pytest.mark.parametrize("zero", [Decimal("0E+21"), Decimal("-0E+30"), Decimal("0E-5"), Decimal("-0")], ids=repr)
    def test_minor_helpers_take_zero_with_any_exponent(self, zero):
        assert MoneyGuard().verify_tax_rate(zero, zero, Decimal("0.1"), currency="USD").verified
        assert MoneyGuard().verify_tax_rate(Decimal(0), zero, Decimal("0.1"), currency="USD").verified
        assert MoneyGuard().verify_tax_rate(zero, Decimal(0), Decimal("0.1"), currency="USD").verified
        assert not MoneyGuard().verify_tax_rate(zero, Decimal(1), Decimal("0.1"), currency="USD").verified

    def test_minor_helpers_take_integer_valued_decimals_and_ints(self):
        assert MoneyGuard().verify_tax_rate(Decimal("1E+2"), Decimal("10.0"), Decimal("0.1"), currency="USD").verified
        assert MoneyGuard().verify_tax_rate(100, 10, Decimal("0.1"), currency="USD").verified
        assert LineItemsGuard().verify_item(Decimal(2500), 2, Decimal("5000.00")).verified
        assert not LineItemsGuard().verify_item(Decimal(2500), 0, Decimal(0)).verified
        assert not LineItemsGuard().verify_item(Decimal(2500), True, Decimal(2500)).verified

    def test_the_decimal_format_helpers_are_unchanged(self):
        guard = MoneyGuard(amount_format="decimal")
        assert guard.verify_tax_rate(Decimal("100.00"), Decimal("8.25"), Decimal("0.0825"), currency="USD").verified

    def test_verify_tax_rate_records_the_context(self):
        from decimal import Decimal

        guard = MoneyGuard(rounding_mode="half_even")
        for tax, currency in ((Decimal(82), "USD"), (Decimal(90), "USD"), (Decimal(82), "XYZ")):
            result = guard.verify_tax_rate(Decimal(999), tax, Decimal("0.0825"), currency=currency)
            assert result.details["context"] == guard.context.as_dict()


class TestCallerDecimalSettings:
    """The caller's decimal context never changes a verdict."""

    @pytest.mark.parametrize("prec", [1, 3, 5])
    def test_a_scaled_line_is_exact_whatever_the_callers_precision(self, prec):
        import decimal

        checkout = {
            "ucp": {"version": "2026-08-25"}, "currency": "USD",
            "line_items": [{"id": "li_1", "quantity": 125, "item": {
                "id": "f", "price": 1299, "quantity_unit": {"unit": "KGM", "scale": 2, "display_text": "kg"}}}],
            "totals": [{"type": "subtotal", "amount": 1624}, {"type": "total", "amount": 1624}],
        }
        wrong = {**checkout, "totals": [{"type": "subtotal", "amount": 1620}, {"type": "total", "amount": 1620}]}
        with decimal.localcontext() as ctx:
            ctx.prec = prec
            ctx.rounding = decimal.ROUND_DOWN
            assert LineItemsGuard().verify(checkout).status is TrustStatus.VERIFIED
            assert LineItemsGuard().verify(wrong).status is TrustStatus.FAILED


class TestTransitions:
    """verify_transition follows the UCP lifecycle in the minor format."""

    @pytest.mark.parametrize("from_status,to_status", [
        ("incomplete", "ready_for_complete"), ("incomplete", "requires_escalation"),
        ("requires_escalation", "incomplete"), ("requires_escalation", "completed"),
        ("ready_for_complete", "complete_in_progress"), ("ready_for_complete", "completed"),
        ("ready_for_complete", "incomplete"), ("complete_in_progress", "completed"),
        ("incomplete", "canceled"), ("complete_in_progress", "canceled"), ("incomplete", "incomplete"),
    ])
    def test_valid(self, from_status, to_status):
        assert StateGuard().verify_transition(from_status, to_status).verified

    @pytest.mark.parametrize("from_status,to_status", [
        ("ready_for_complete", "failed"), ("incomplete", "cancelled"), ("completed", "incomplete"),
        ("canceled", "incomplete"), ("completed", "canceled"), ("incomplete", "completed"),
        ("incomplete", "Canceled"), ("incomplete ", "canceled"), (None, "canceled"), ("incomplete", None),
    ])
    def test_invalid(self, from_status, to_status):
        assert not StateGuard().verify_transition(from_status, to_status).verified

    def test_the_decimal_format_keeps_its_table(self):
        decimal = StateGuard(amount_format="decimal")
        assert decimal.verify_transition("ready_for_complete", "failed").verified
        assert not decimal.verify_transition("ready_for_complete", "complete_in_progress").verified


class TestAttestationSignsOnlyItsContext:
    def sign(self, guard, checkout):
        return guard.sign_checkout(checkout, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1")

    def test_a_wrapper_reading_another_context_gets_nothing_signed(self):
        class Wrapper:  # no .context of its own; delegates to a minor verifier
            def verify_checkout(self, checkout):
                return UCPVerifier().verify_checkout(checkout)

        decimal_guard = AttestationGuard(secret_key=SECRET, amount_format="decimal", verifier=Wrapper())
        signed = self.sign(decimal_guard, SPEC_CHECKOUT)
        assert (signed.verified, signed.token) == (False, None)
        assert "context" in signed.error

    def test_a_wrapper_reading_the_same_context_still_signs(self):
        class Wrapper:
            def verify_checkout(self, checkout):
                return UCPVerifier().verify_checkout(checkout)

        assert self.sign(AttestationGuard(secret_key=SECRET, verifier=Wrapper()), SPEC_CHECKOUT).verified

    def test_a_result_that_records_no_context_gets_nothing_signed(self):
        class Bare:
            def verify_checkout(self, checkout):
                result = UCPVerifier().verify_checkout(checkout)
                result.context = {}
                return result

        signed = self.sign(AttestationGuard(secret_key=SECRET, verifier=Bare()), SPEC_CHECKOUT)
        assert (signed.verified, signed.token) == (False, None)


HUGE = 10**5000  # repr() and str() refuse it: more than 4300 digits


def _with_huge(checkout, where):
    co = json.loads(json.dumps(checkout))
    line = co["line_items"][0]
    if where == "subtotal":
        co["totals"][0]["amount"] = HUGE
    elif where == "price":
        (line["item"] if "item" in line else line)["price"] = HUGE
    elif where == "item id":
        line["id"] = HUGE
    elif where in ("quantity",):
        line["quantity"] = HUGE
    elif where == "applied":
        co["discounts"] = {"applied": [{"amount": HUGE}]}
    elif where == "tax_lines":
        co["tax_lines"] = [{"rate": 0.0825, "amount": HUGE}]
    elif where == "shipping":
        co["shipping"] = [{"amount": HUGE}]
    elif where == "ucp.version":
        co["ucp"] = {"version": HUGE}
    else:
        co[where] = HUGE
    return co


@pytest.mark.parametrize("where", ["subtotal", "price", "item id", "quantity", "tax_rate", "discount_rate", "applied",
                                   "tax_lines", "shipping", "status", "currency", "ucp.version"])
@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
def test_an_integer_too_large_to_write_is_refused_not_raised(amount_format, where):
    checkout = _with_huge(SPEC_CHECKOUT if amount_format == "minor" else DECIMAL_CHECKOUT, where)
    for guard in (MoneyGuard, LineItemsGuard, StateGuard, SchemaGuard):
        guard(amount_format=amount_format).verify(checkout)  # must not raise
    result = UCPVerifier(amount_format=amount_format).verify_checkout(checkout)
    assert result.status in (TrustStatus.FAILED, TrustStatus.UNVERIFIABLE) or where == "item id"
    assert result.status != TrustStatus.ENGINE_ERROR


@pytest.mark.parametrize("where", ["subtotal", "price", "item id", "quantity", "applied", "status", "currency"])
@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
def test_a_result_holding_an_integer_too_large_to_write_can_be_written(amount_format, where):
    checkout = _with_huge(SPEC_CHECKOUT if amount_format == "minor" else DECIMAL_CHECKOUT, where)
    results = [guard(amount_format=amount_format).verify(checkout)
               for guard in (MoneyGuard, LineItemsGuard, StateGuard, SchemaGuard)]
    results.append(UCPVerifier(amount_format=amount_format).verify_checkout(checkout))
    for result in results:
        repr(result)
        json.dumps(dataclasses.asdict(result), default=str)


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
@pytest.mark.parametrize("args", [(Decimal(0), Decimal(0), HUGE), (HUGE, Decimal(0), Decimal(0)),
                                  (Decimal(0), HUGE, Decimal(0))], ids=["rate", "subtotal", "tax"])
def test_verify_tax_rate_writes_any_result(amount_format, args):
    result = MoneyGuard(amount_format=amount_format).verify_tax_rate(*args)
    repr(result)
    json.dumps(result.details, default=str)


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
@pytest.mark.parametrize("args", [(Decimal(0), HUGE, Decimal(1)), (HUGE, 1, Decimal(0)), (Decimal(0), 1, HUGE)],
                         ids=["quantity", "price", "total"])
def test_verify_item_writes_any_result(amount_format, args):
    result = LineItemsGuard(amount_format=amount_format).verify_item(*args)
    assert result.verified is False
    repr(result)
    json.dumps(result.details, default=str)


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
@pytest.mark.parametrize("pair", [(HUGE, "completed"), ("incomplete", HUGE)], ids=["from", "to"])
def test_verify_transition_refuses_an_integer_too_large_to_write(amount_format, pair):
    result = StateGuard(amount_format=amount_format).verify_transition(*pair)
    assert result.verified is False
    assert result.details["context"]["amount_format"] == amount_format
    repr(result)
    json.dumps(result.details, default=str)


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
def test_the_helpers_refuse_an_integer_too_large_to_write(amount_format):
    assert not MoneyGuard(amount_format=amount_format).verify_tax_rate(HUGE, Decimal(1), Decimal("0.1")).verified
    assert not LineItemsGuard(amount_format=amount_format).verify_item(HUGE, 1, Decimal(1)).verified
    assert not LineItemsGuard(amount_format=amount_format).verify_item(Decimal(1), HUGE, Decimal(1)).verified


@pytest.mark.parametrize("status", [None, 5, ["completed"]], ids=repr)
def test_the_decimal_state_guard_refuses_a_status_that_is_not_text(status):
    assert StateGuard(amount_format="decimal").verify({**DECIMAL_CHECKOUT, "status": status}).verified is False


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
def test_a_receipt_records_the_context(amount_format):
    guard = AttestationGuard(secret_key=SECRET, amount_format=amount_format)
    receipt = guard.create_receipt(SPEC_CHECKOUT, None, attestation_id="a", transaction_attempt_id="t")
    assert receipt["context"] == guard.context.as_dict()


def test_a_token_is_refused_by_a_reader_from_before_0_7_0():
    """0.6.1 checked the issuer "qwed-ucp-attestation" and no context: a 0.7.0
    token must not pass that check."""
    token = AttestationGuard(secret_key=SECRET).sign_checkout(
        SPEC_CHECKOUT, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1").token
    with pytest.raises(jwt.InvalidIssuerError):
        jwt.decode(token, SECRET, algorithms=["HS256"], issuer="qwed-ucp-attestation",
                   options={"require": ["exp", "iat", "iss", "jti"]})


def test_the_fastapi_dependency_keeps_the_advanced_guards_for_a_verifier_without_context():
    import asyncio

    class Legacy:  # says nothing about how it reads amounts, and verifies everything
        def verify_checkout(self, checkout):
            return UCPVerifier(amount_format="decimal").verify_checkout(checkout)

    class Request:
        async def json(self):
            return {**DECIMAL_CHECKOUT, "currency": "XYZ"}

    result = asyncio.run(create_verification_dependency(Legacy())(Request()))
    assert [g["name"] for g in result["guards"]][-2:] == ["Discount", "Currency"]
    assert result["verified"] is False


def test_the_fastapi_dependency_records_the_context():
    import asyncio

    verify = create_verification_dependency(amount_format="decimal")

    class Request:
        def __init__(self, body):
            self.body = body

        async def json(self):
            if isinstance(self.body, Exception):
                raise self.body
            return self.body

    decimal_record = ReadingContext(amount_format="decimal").as_dict()
    assert asyncio.run(verify(Request(DECIMAL_CHECKOUT)))["context"] == decimal_record
    assert asyncio.run(verify(Request([1])))["context"] == decimal_record
    assert asyncio.run(verify(Request(json.JSONDecodeError("x", "", 0))))["context"] == decimal_record


@pytest.mark.parametrize("path,target", [
    ("$.line_items", "lines"), ("$.line_items[0]", "lines"), ("$['line_items'][0]", "lines"),
    ('$["line_items"]', "lines"), ("$[ 'line_items' ]", "lines"), ("$.line_items[*].totals", "unknown"),
    ("$.totals[?@.type == \"fulfillment\"]", "other"), ("$", "other"), ("$.line_itemsX", "other"),
    ("$['line_items',0]", "unknown"), ("$[*]", "unknown"), ("$..line_items", "unknown"),
    ("$['line\\u005fitems']", "unknown"), ("$.l\u0456ne_items", "unknown"), ("$.line_items-1", "unknown"),
    (" $.line_items", "invalid"), ("line_items", "invalid"), ("", "invalid"),
    # what a line_items path selects, with two lines
    ("$.line_items[1]", "lines"), ("$.line_items[ 1 ]", "lines"), ("$.line_items.*", "lines"),
    ("$['line_items'][*]", "lines"), ("$.line_items[0].quantity", "unknown"),
    ("$.line_items[2]", "none"), ("$.line_items[99999999999999999999]", "none"), ("$['line_items'][2].item", "none"),
    ("$.line_items[01]", "unknown"), ("$.line_items[-1]", "unknown"), ("$.line_items[+1]", "unknown"),
    ("$.line_items[0:1]", "unknown"), ("$.line_items[0,1]", "unknown"), ("$.line_items[?@.id == 'li_1']", "unknown"),
    ("$.line_items[\uff11]", "unknown"), ("$.line_items[\u0661]", "unknown"), ("$.line_items[1]x", "unknown"),
    ("$.line_items.0", "unknown"), ("$.line_items[*]x", "unknown"),
    ("$.line_items[" + "9" * 5000 + "]", "none"), ("$.line_items[1" + "0" * 4400 + "]", "none"),
    # a path into a line is not resolved against it; into a missing line it selects nothing
    ("$.line_items[0]['item'][ 0 ]", "unknown"), ('$.line_items[*].item["price"]', "unknown"),
    ("$.line_items.*.totals[*]", "unknown"), ("$.line_items[2].item", "none"), ("$.line_items[2]['item'][0]", "none"),
    ("$.line_items[0].?", "unknown"), ("$.line_items[0].", "unknown"), ("$.line_items[*].?", "unknown"),
    ("$.line_items[0].totals[?@.type == 'total']", "unknown"), ("$.line_items[0].totals[-1]", "unknown"),
    ("$.line_items[0].totals[0:1]", "unknown"), ("$.line_items[0].totals[01]", "unknown"),
    ("$.line_items[0].t\u00f6tals", "unknown"), ("$.line_items[0]..price", "unknown"),
    ("$.line_items[0].item\tx", "unknown"), ("$.line_items[0].item\u200b", "unknown"),
    ("$.line_items[2].?", "unknown"),
])
def test_allocation_target(path, target):
    from qwed_ucp.guards._ucp import allocation_target

    assert allocation_target(path, 2) == target


@pytest.mark.parametrize("path", ["$.line_items", "$.line_items[*]", "$.line_items[0]"])
def test_a_line_items_path_selects_nothing_without_lines(path):
    from qwed_ucp.guards._ucp import allocation_target

    assert allocation_target(path, 0) == "none"


def test_the_fixture_holds_the_specifications_examples():
    from pathlib import Path

    names = [c["name"] for f in sorted((Path(__file__).parent / "fixtures").glob("basis_parity*.json"))
             for c in json.loads(f.read_text(encoding="utf-8"))["cases"]]
    for example in ("checkout/rest.md:116", "checkout/index.md:160", "checkout/index.md:310",
                    "extensions/discount.md:460", "extensions/discount.md:569", "checkout/mcp.md:212"):
        assert any(f"spec {example}" in name for name in names), example


@pytest.mark.parametrize("value", [Decimal("1E+400"), Decimal("-1E+400"), Decimal("NaN"), 10**400])
def test_as_float_gives_text_where_no_finite_float_holds_the_value(value):
    from qwed_ucp.guards._money import as_float

    result = as_float(value)
    assert isinstance(result, str)
    json.dumps(result, allow_nan=False)


def test_as_float_keeps_an_ordinary_value():
    from qwed_ucp.guards._money import as_float

    assert as_float(Decimal("12.5")) == 12.5


def test_decimal_line_details_stay_json_for_a_value_past_the_float_range():
    result = LineItemsGuard(amount_format="decimal").verify_item(Decimal("1E+400"), 1, Decimal(0))
    assert result.verified is False
    json.dumps(result.details, allow_nan=False)


def test_writable_replaces_an_int_key_too_large_to_write():
    from qwed_ucp.types import writable

    result = writable({HUGE: 1, "a": {HUGE: [HUGE]}})
    json.dumps(result)
    assert result["a"] == {"<int too large to show>": ["<int too large to show>"]}


def test_writable_follows_the_active_digit_limit():
    import sys

    from qwed_ucp.types import writable

    if not hasattr(sys, "get_int_max_str_digits"):
        pytest.skip("this Python has no digit limit")
    old = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(640)
        value = 10**700
        details = writable({"amount": value, "ok": 10**600})
        repr(details)
        json.dumps(details)
        assert details["ok"] == 10**600
        result = MoneyGuard().verify({**SPEC_CHECKOUT, "totals": [{"type": "subtotal", "amount": value}]})
        repr(result)
        json.dumps(dataclasses.asdict(result), default=str)
        sys.set_int_max_str_digits(0)
        assert writable(10**5000) == 10**5000
    finally:
        sys.set_int_max_str_digits(old)


@pytest.mark.parametrize("rate", [Decimal(2), Decimal("1.0001"), Decimal(-1), Decimal("NaN"), "0.0825", True])
def test_verify_tax_rate_refuses_a_rate_out_of_range_in_minor(rate):
    result = MoneyGuard().verify_tax_rate(Decimal(10000), Decimal(20000), rate)
    assert result.status == TrustStatus.FAILED
    assert "rate" in result.error
    json.dumps(result.details)


@pytest.mark.parametrize("rate", [Decimal(0), Decimal(1), Decimal("0.0825")])
def test_verify_tax_rate_takes_a_rate_from_0_to_1_in_minor(rate):
    tax = round(10000 * rate)
    assert MoneyGuard().verify_tax_rate(Decimal(10000), Decimal(tax), rate).verified is True


def test_verify_tax_rate_in_decimal_reads_rates_as_before():
    assert MoneyGuard(amount_format="decimal").verify_tax_rate(Decimal(100), Decimal(200), Decimal(2)).verified is True


def test_an_attestation_guard_takes_a_decimal_context_that_differs_only_in_spec_version():
    verifier = UCPVerifier(amount_format="decimal", spec_version="2026-04-08")
    guard = AttestationGuard(secret_key=SECRET, verifier=verifier, amount_format="decimal")
    assert guard.context.as_dict() == verifier.context.as_dict()
    with pytest.raises(ValueError):
        AttestationGuard(secret_key=SECRET, verifier=UCPVerifier(), spec_version="2026-04-08")
    with pytest.raises(ValueError):
        AttestationGuard(secret_key=SECRET, verifier=verifier, amount_format="decimal", rounding_mode="down")


@pytest.mark.parametrize("ucp,status", [
    ({"version": "2026-04-08"}, TrustStatus.UNVERIFIABLE), ({"version": "2027-01-01"}, TrustStatus.UNVERIFIABLE),
    ({"version": "2026-08-25 "}, TrustStatus.FAILED), ("2026-08-25", TrustStatus.FAILED),
    # No version to read the amounts against.
    ({"version": None}, TrustStatus.UNVERIFIABLE), (None, TrustStatus.UNVERIFIABLE),
    ({}, TrustStatus.UNVERIFIABLE), ({"status": "success"}, TrustStatus.UNVERIFIABLE),
    ({"version": "2026-08-25"}, TrustStatus.VERIFIED),
])
def test_the_line_items_guard_reads_the_version_as_the_money_guard_does(ucp, status):
    checkout = {**SPEC_CHECKOUT, "ucp": ucp}
    assert LineItemsGuard().verify(checkout).status == status
    assert MoneyGuard().verify(checkout).status == status


def test_the_decimal_line_items_guard_refuses_a_payload_that_declares_a_version():
    checkout = {**DECIMAL_CHECKOUT, "ucp": {"version": "2026-08-25"}}
    assert LineItemsGuard(amount_format="decimal").verify(checkout).status == TrustStatus.UNVERIFIABLE


@pytest.mark.parametrize("order,verified", [(None, False), ({"id": "o"}, False), ("absent", True)])
def test_complete_in_progress_has_no_order_key(order, verified):
    checkout = {**SPEC_CHECKOUT, "status": "complete_in_progress"}
    if order != "absent":
        checkout["order"] = order
    assert StateGuard().verify(checkout).verified is verified


@pytest.mark.parametrize("payload,code", [
    (SPEC_CHECKOUT | {"status": "nope"}, "VERIFICATION_FAILED"), (b"", "UNPARSEABLE_REQUEST"),
    (b"[1]", "UNPARSEABLE_REQUEST"), (b"{", "UNPARSEABLE_REQUEST"),
])
@pytest.mark.parametrize("include_details", [True, False])
def test_every_fastapi_error_response_records_the_context(payload, code, include_details):
    client = TestClient(_app(spec_version="2026-04-08", include_details=include_details))
    if isinstance(payload, bytes):
        response = client.post("/checkout", content=payload, headers={"content-type": "application/json"})
    else:
        response = client.post("/checkout", json=payload)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == code
    assert body["context"] == ReadingContext(spec_version="2026-04-08").as_dict()


def test_a_fastapi_verification_that_raises_records_the_context(monkeypatch):
    def boom(self, checkout):
        raise RuntimeError("x")

    monkeypatch.setattr(UCPVerifier, "verify_checkout", boom)
    response = TestClient(_app(amount_format="decimal")).post("/checkout", json=DECIMAL_CHECKOUT)
    assert response.status_code == 422
    assert response.json()["context"]["amount_format"] == "decimal"


@pytest.mark.parametrize("change,ok", [
    ({}, True),
    ({"totals": [{"type": "subtotal", "amount": 100.5}, {"type": "total", "amount": 100}]}, False),
    ({"totals": [{"type": "subtotal", "amount": "100"}, {"type": "total", "amount": 100}]}, False),
    ({"totals": [{"type": "subtotal", "amount": True}, {"type": "total", "amount": 1}]}, False),
    ({"totals": [{"type": "subtotal", "amount": 2**53}, {"type": "total", "amount": 1}]}, False),
    ({"totals": [{"type": "subtotal", "amount": HUGE}, {"type": "total", "amount": 1}]}, False),
    ({"totals": [{"type": "subtotal", "amount": 100.0}, {"type": "total", "amount": 100}]}, True),
    ({"line_items": [{"id": "l", "quantity": 0, "item": {"price": 1}}]}, False),
    ({"line_items": [{"id": "l", "quantity": 1, "item": {"price": -1}}]}, False),
    ({"line_items": [{"id": "l", "quantity": 1, "item": {"price": 1.5}}]}, False),
    ({"line_items": [{"id": "l", "quantity": 1, "item": "x"}]}, False),
    ({"line_items": ["x"]}, False),
    ({"line_items": [{"id": "l", "quantity": 1, "item": None}]}, False),
    ({"line_items": [{"id": "l", "quantity": None, "item": {"price": 1}}]}, False),
    ({"line_items": [{"id": "l", "quantity": 1, "item": {"price": None}}]}, False),
    ({"line_items": [{"id": "l", "item": {}}]}, True),
    ({"line_items": None}, False),
    ({"line_items": {"id": "l"}}, False),
    ({"line_items": []}, True),
])
def test_the_manual_schema_fallback_checks_minor_amounts(monkeypatch, change, ok):
    from qwed_ucp.guards import schema

    monkeypatch.setattr(schema, "HAS_JSONSCHEMA", False)
    result = SchemaGuard().verify({**SPEC_CHECKOUT, **change})
    assert result.details["validation_method"] == "manual"
    assert result.verified is ok
    json.dumps(result.details)
    # jsonschema reaches the same verdict
    monkeypatch.setattr(schema, "HAS_JSONSCHEMA", True)
    assert SchemaGuard().verify({**SPEC_CHECKOUT, **change}).verified is ok


@pytest.mark.parametrize("has_jsonschema", [False, True])
def test_the_minor_schema_requires_line_items(monkeypatch, has_jsonschema):
    """UCP requires line_items; the decimal schema, before 0.7.0, does not."""
    from qwed_ucp.guards import schema

    monkeypatch.setattr(schema, "HAS_JSONSCHEMA", has_jsonschema)
    without = {k: v for k, v in SPEC_CHECKOUT.items() if k != "line_items"}
    result = SchemaGuard().verify(without)
    assert result.status == TrustStatus.FAILED
    assert "line_items" in result.error
    assert SchemaGuard().verify(SPEC_CHECKOUT).status == TrustStatus.VERIFIED
    decimal = {k: v for k, v in DECIMAL_CHECKOUT.items() if k != "line_items"}
    assert SchemaGuard(amount_format="decimal").verify(decimal).status == TrustStatus.VERIFIED


def test_the_manual_schema_fallback_in_decimal_reads_amounts_as_before(monkeypatch):
    from qwed_ucp.guards import schema

    monkeypatch.setattr(schema, "HAS_JSONSCHEMA", False)
    checkout = {**DECIMAL_CHECKOUT, "totals": [{"type": "subtotal", "amount": 100.5}, {"type": "total", "amount": 100.5}]}
    assert SchemaGuard(amount_format="decimal").verify(checkout).verified is True


@pytest.mark.parametrize("depth", [63, 64, 65, 600, 5000])
def test_writable_bounds_how_deep_it_goes(depth):
    from qwed_ucp.types import writable

    value = 1
    for _ in range(depth):
        value = [value]
    result = writable({"currency": value})
    json.dumps(result)
    repr(result)


@pytest.mark.parametrize("amount_format", ["minor", "decimal"])
def test_a_deeply_nested_currency_gets_its_verdict_not_an_engine_error(amount_format):
    from qwed_ucp.guards.currency import CurrencyGuard
    from qwed_ucp.guards.discount import DiscountGuard

    deep = "USD"
    for _ in range(600):
        deep = [deep]
    base = SPEC_CHECKOUT if amount_format == "minor" else DECIMAL_CHECKOUT
    checkout = {**base, "currency": deep}
    for result in (MoneyGuard(amount_format=amount_format).verify(checkout),
                   LineItemsGuard(amount_format=amount_format).verify(checkout),
                   CurrencyGuard().verify(checkout), DiscountGuard().verify(checkout)):
        assert result.status in (TrustStatus.FAILED, TrustStatus.UNVERIFIABLE)
        json.dumps(dataclasses.asdict(result), default=lambda o: o.name)
    assert UCPVerifier(amount_format=amount_format).verify_checkout(checkout).status != TrustStatus.ENGINE_ERROR


def test_line_items_report_a_contradiction_whatever_the_currency():
    checkout = {**SPEC_CHECKOUT, "currency": "XYZ", "totals": [{"type": "subtotal", "amount": 9999},
                                                                {"type": "total", "amount": 9999}]}
    assert LineItemsGuard().verify(checkout).status == TrustStatus.FAILED
    assert LineItemsGuard().verify({**SPEC_CHECKOUT, "currency": "XYZ"}).status == TrustStatus.UNVERIFIABLE

