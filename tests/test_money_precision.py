"""Money precision: ISO 4217 minor units and one rounding mode (#50)."""

import decimal
import random
from decimal import Decimal as D

import pytest
from hypothesis import given
from hypothesis import strategies as st

from qwed_ucp.core import UCPVerifier
from qwed_ucp.guards._money import (
    ISO_4217_MINOR_UNITS,
    decimal_places,
    fits_minor_units,
    minor_units_for,
    parse_rate,
    round_money,
    to_amount,
)
from qwed_ucp.guards.currency import CurrencyGuard
from qwed_ucp.guards.discount import DiscountGuard
from qwed_ucp.guards.fee import FeeGuard
from qwed_ucp.guards.line_items import LineItemsGuard
from qwed_ucp.guards.money import MoneyGuard
from qwed_ucp.guards.refund import RefundGuard
from qwed_ucp.guards.tip import TipGuard
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware
from qwed_ucp.types import TrustStatus

THREE_DECIMAL = ["BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"]
ZERO_DECIMAL = [
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
    "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF",
]


def checkout(currency, price, subtotal, total):
    return {
        "currency": currency,
        "status": "ready_for_complete",
        "line_items": [{"id": "sku-1", "quantity": 1, "price": price}],
        "totals": [
            {"type": "subtotal", "amount": subtotal},
            {"type": "total", "amount": total},
        ],
    }


def totals(currency, amount):
    return {"currency": currency, "totals": [{"type": "total", "amount": amount}]}


async def _app(scope, receive, send):
    return None


class TestMinorUnitTable:
    def test_table_matches_iso_list_one(self):
        assert len(ISO_4217_MINOR_UNITS) == 165
        assert sorted(c for c, u in ISO_4217_MINOR_UNITS.items() if u == 3) == THREE_DECIMAL
        assert sorted(c for c, u in ISO_4217_MINOR_UNITS.items() if u == 0) == ZERO_DECIMAL
        assert sorted(c for c, u in ISO_4217_MINOR_UNITS.items() if u == 4) == ["CLF", "UYW"]
        assert ISO_4217_MINOR_UNITS["IDR"] == 2

    @pytest.mark.parametrize("code", ["XAU", "XAG", "XDR", "XTS", "XXX", "CUC", "HRK", "ANG"])
    def test_non_payment_and_withdrawn_codes_are_unknown(self, code):
        assert minor_units_for(code) is None

    @pytest.mark.parametrize(
        "code",
        [
            "",
            "KW",
            "KWDD",
            " KWD",
            "KWD ",
            "K\tWD",
            "K-WD",
            "КWD",  # Cyrillic capital Ka
            "ΚWD",  # Greek capital Kappa
            "ＫＷＤ",  # fullwidth KWD
            "K​WD",  # zero-width space
            "ınr",  # dotless i upper-cases to "INR"
            "uſd",  # long s upper-cases to "USD"
            None,
            123,
            b"KWD",
        ],
    )
    def test_codes_that_only_look_known_are_refused(self, code):
        assert minor_units_for(code) is None

    def test_lower_case_ascii_codes_still_resolve(self):
        assert minor_units_for("kwd") == 3
        assert minor_units_for("Jpy") == 0


class TestHelpers:
    @pytest.mark.parametrize(
        ("value", "places"),
        [("1", 0), ("1.0", 0), ("1.50", 1), ("0.125", 3), ("1E+3", 0), ("1E-3", 3),
         ("-0.005", 3), ("0", 0), ("0.000", 0), ("100.0100", 2)],
    )
    def test_decimal_places(self, value, places):
        assert decimal_places(D(value)) == places

    @pytest.mark.parametrize(
        ("amount", "rounded"),
        [("0.125", "0.13"), ("0.135", "0.14"), ("0.124999", "0.12"),
         ("-0.125", "-0.13"), ("2.5", "3")],
    )
    def test_round_half_up(self, amount, rounded):
        places = decimal_places(D(rounded))
        assert round_money(D(amount), places) == D(rounded)

    def test_rounding_ignores_the_callers_decimal_context(self):
        with decimal.localcontext() as ctx:
            ctx.prec = 3
            ctx.rounding = decimal.ROUND_FLOOR
            assert round_money(D("12345.125"), 2) == D("12345.13")

    def test_rounding_a_large_amount_does_not_overflow_precision(self):
        assert round_money(D(10) ** 30 + D("0.005"), 2) == D(10) ** 30 + D("0.01")

    @pytest.mark.parametrize("value", [True, False, "NaN", "Infinity", "-inf", "abc", "", None, [1], float("nan")])
    def test_to_amount_refuses_non_numbers(self, value):
        assert to_amount(value) is None

    def test_to_amount_reads_floats_through_str(self):
        assert to_amount(0.1) == D("0.1")
        assert fits_minor_units(to_amount(10.005), 2) is False


class TestCurrencyGuard:
    @pytest.mark.parametrize("code", THREE_DECIMAL)
    def test_three_decimal_codes_are_known(self, code):
        assert CurrencyGuard().verify(totals(code, 12.345)).verified is True
        result = CurrencyGuard().verify(totals(code, "12.3456"))
        assert result.verified is False
        assert "allows 3 decimal places" in result.error

    @pytest.mark.parametrize("code", ZERO_DECIMAL)
    @pytest.mark.parametrize("amount", [1000.5, "1000.5", D("1000.5")])
    def test_zero_decimal_codes_refuse_fractions(self, code, amount):
        result = CurrencyGuard().verify(totals(code, amount))
        assert result.verified is False
        assert "doesn't use decimal places" in result.error

    @pytest.mark.parametrize("amount", [1000, 1000.0, "1000", "1000.00", D("1E+3")])
    def test_zero_decimal_codes_take_whole_amounts(self, amount):
        assert CurrencyGuard().verify(totals("CLP", amount)).verified is True

    def test_idr_has_two_minor_units(self):
        assert CurrencyGuard().verify(totals("IDR", 15000.5)).verified is True
        assert CurrencyGuard().verify(totals("IDR", "15000.505")).verified is False

    def test_usd_refuses_a_fraction_of_a_cent(self):
        assert CurrencyGuard().verify(totals("USD", "10.01")).verified is True
        assert CurrencyGuard().verify(totals("USD", "10.005")).verified is False
        assert CurrencyGuard().verify(totals("USD", 0.1 + 0.2)).verified is False

    @pytest.mark.parametrize("code", ["XAU", "XYZ", "CUC"])
    def test_unknown_code_is_unverifiable(self, code):
        result = CurrencyGuard().verify(totals(code, 1))
        assert result.verified is False
        assert result.status == TrustStatus.UNVERIFIABLE

    @pytest.mark.parametrize("code", ["КWD", "ＫＷＤ", "K​W", "ınr", " KW", ""])
    def test_look_alike_codes_are_refused(self, code):
        result = CurrencyGuard().verify(totals(code, 1))
        assert result.verified is False
        assert "3-letter code" in result.error

    def test_four_letter_codes_stay_refused(self):
        assert "3-letter code" in CurrencyGuard().verify(totals("USDT", 1)).error

    @pytest.mark.parametrize("amount", ["NaN", "Infinity", True, "abc", [1]])
    def test_non_numeric_amount_is_refused(self, amount):
        assert CurrencyGuard().verify(totals("USD", amount)).verified is False

    def test_malformed_totals_are_refused(self):
        assert CurrencyGuard().verify({"currency": "USD", "totals": "10"}).verified is False
        assert CurrencyGuard().verify({"currency": "USD", "totals": [10]}).verified is False

    def test_custom_currencies(self):
        assert CurrencyGuard({"XYZ"}).verify(totals("XYZ", "1.25")).verified is True
        assert CurrencyGuard({"XYZ"}).verify(totals("XYZ", "1.255")).verified is False
        assert CurrencyGuard({"XYZ": 3}).verify(totals("XYZ", "1.255")).verified is True
        assert CurrencyGuard({"xyz": 0}).verify(totals("XYZ", "1.5")).verified is False
        with pytest.raises(TypeError):
            CurrencyGuard("XYZ")
        with pytest.raises(ValueError):
            CurrencyGuard({"XİZ": 2})
        with pytest.raises(ValueError):
            CurrencyGuard({"XYZ": 19})

    def test_conversion_rounds_to_the_target_currency(self):
        guard = CurrencyGuard()
        assert guard.verify_conversion(D("10"), "USD", "KWD", D("3.079"), D("0.30791")).verified is True
        assert guard.verify_conversion(D("10"), "USD", "KWD", D("3.08"), D("0.30791")).verified is False
        assert guard.verify_conversion(D("1.5"), "USD", "JPY", D("225"), D("150.3")).verified is True
        assert guard.verify_conversion(D("1.5"), "USD", "JPY", D("225.45"), D("150.3")).verified is False

    def test_conversion_rounds_half_up_and_does_not_round_the_claim(self):
        guard = CurrencyGuard()
        # 2.5 * 0.05 = 0.125: half up gives 0.13 (half even gave 0.12)
        assert guard.verify_conversion(D("2.5"), "EUR", "USD", D("0.13"), D("0.05")).verified is True
        assert guard.verify_conversion(D("2.5"), "EUR", "USD", D("0.125"), D("0.05")).verified is False
        assert guard.verify_conversion(D("2.5"), "EUR", "USD", D("0.12"), D("0.05")).verified is False

    def test_conversion_to_unknown_currency_is_unverifiable(self):
        result = CurrencyGuard().verify_conversion(D("1"), "USD", "XAU", D("1"), D("1"))
        assert result.status == TrustStatus.UNVERIFIABLE


class TestCoreMinorUnits:
    def test_kwd_total_three_fils_high_is_refused(self):
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout("KWD", 12.341, 12.341, 12.344)).verified is False

    def test_kwd_exact_total_verifies(self):
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout("KWD", 12.341, 12.341, 12.341)).verified is True

    @pytest.mark.parametrize("total", ["12.342", "12.340", "12.3405"])
    def test_kwd_total_one_fils_off_or_finer_is_refused(self, total):
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout("KWD", 12.341, 12.341, total)).verified is False

    @pytest.mark.parametrize("code", ["kwd", "Kwd"])
    def test_case_of_the_code_does_not_change_the_precision(self, code):
        assert MoneyGuard(amount_format="decimal").verify(checkout(code, 1, "12.341", "12.344")).verified is False

    def test_jpy_fraction_is_refused(self):
        assert MoneyGuard(amount_format="decimal").verify(checkout("JPY", 1000, "1000.4", "1000.4")).verified is False
        assert MoneyGuard(amount_format="decimal").verify(checkout("JPY", 1000, 1000, 1000)).verified is True

    @pytest.mark.parametrize("code", ["XYZ", "XAU", "КWD"])
    def test_unknown_currency_is_unverifiable_on_the_core_path(self, code):
        result = MoneyGuard(amount_format="decimal").verify(checkout(code, 1, "1", "1"))
        assert result.status == TrustStatus.UNVERIFIABLE
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout(code, 1, "1", "1")).verified is False

    def test_missing_currency_checks_two_places(self):
        guard = MoneyGuard(amount_format="decimal")
        assert guard.verify({"totals": [{"type": "subtotal", "amount": "1.00"},
                                        {"type": "total", "amount": "1.00"}]}).verified is True
        assert guard.verify({"totals": [{"type": "subtotal", "amount": "1.005"},
                                        {"type": "total", "amount": "1.01"}]}).verified is False

    def test_claimed_total_is_not_rounded(self):
        result = MoneyGuard(amount_format="decimal").verify(checkout("USD", 10, "10.00", "10.004"))
        assert result.verified is False
        assert result.details["too_precise"] == ["total"]

    def test_sub_cent_component_needs_proof_and_is_refused(self):
        co = checkout("USD", 10, "10.00", "10.00")
        co["totals"].insert(1, {"type": "tax", "amount": "0.004"})
        co["tax_rate"] = 0.0004
        assert MoneyGuard(amount_format="decimal").verify(co).verified is False

    def test_small_kwd_component_still_needs_proof(self):
        co = checkout("KWD", 10, "10.000", "10.005")
        co["totals"].insert(1, {"type": "tax", "amount": "0.005"})
        result = MoneyGuard(amount_format="decimal").verify(co)
        assert result.verified is False
        assert result.details["unproven_types"] == ["tax"]
        co["tax_rate"] = 0.0005
        assert MoneyGuard(amount_format="decimal").verify(co).verified is True

    def test_tax_rate_rounds_to_the_currency(self):
        guard = MoneyGuard(amount_format="decimal")
        # 10.005 * 0.0825 = 0.8254125
        assert guard.verify_tax_rate(D("10.005"), D("0.825"), D("0.0825"), currency="KWD").verified is True
        assert guard.verify_tax_rate(D("10.005"), D("0.83"), D("0.0825"), currency="KWD").verified is False
        assert guard.verify_tax_rate(D("10"), D("0.83"), D("0.0825")).verified is True
        assert guard.verify_tax_rate(D("10"), D("1"), D("0.1"), currency="XAU").status == TrustStatus.UNVERIFIABLE


class TestOneCentOvercharge:
    CO = staticmethod(lambda: checkout("USD", 10.00, 10.005, 10.01))

    def test_core_refuses(self):
        assert UCPVerifier(amount_format="decimal").verify_checkout(self.CO()).verified is False

    def test_line_items_refuse(self):
        result = LineItemsGuard(amount_format="decimal").verify(self.CO())
        assert result.verified is False
        assert "more decimal places" in result.error

    def test_middleware_refuses(self):
        result = QWEDUCPMiddleware(_app, amount_format="decimal")._verify_checkout(self.CO())
        assert result["verified"] is False
        assert result["guards_failed"] >= 3

    def test_middleware_refuses_on_a_fresh_instance_after_a_pass(self):
        mw = QWEDUCPMiddleware(_app, amount_format="decimal")
        assert mw._verify_checkout(checkout("USD", 10.00, 10.00, 10.00))["verified"] is True
        assert mw._verify_checkout(self.CO())["verified"] is False

    def test_subtotal_equal_to_the_items_still_verifies(self):
        assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", 10.00, "10.00", "10.00")).verified is True


class TestLineItems:
    def test_exact_line_total_is_accepted(self):
        co = {"currency": "USD", "line_items": [{"id": "a", "quantity": 1, "price": 0.125, "line_total": 0.125}]}
        assert LineItemsGuard(amount_format="decimal").verify(co).verified is True

    @pytest.mark.parametrize(("line_total", "ok"), [("0.13", True), ("0.125", True), ("0.12", False), ("0.1250", True)])
    def test_line_total_is_exact_or_rounded_half_up(self, line_total, ok):
        co = {"currency": "USD", "line_items": [{"id": "a", "quantity": 1, "price": "0.125", "line_total": line_total}]}
        assert LineItemsGuard(amount_format="decimal").verify(co).verified is ok

    def test_subtotal_is_the_sum_of_rounded_lines(self):
        co = checkout("USD", "0.125", "0.13", "0.13")
        assert LineItemsGuard(amount_format="decimal").verify(co).verified is True
        assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", "0.125", "0.12", "0.12")).verified is False

    def test_kwd_lines_round_to_three_places(self):
        assert LineItemsGuard(amount_format="decimal").verify(checkout("KWD", "1.2345", "1.235", "1.235")).verified is True
        assert LineItemsGuard(amount_format="decimal").verify(checkout("KWD", "1.2345", "1.23", "1.23")).verified is False

    def test_jpy_lines_round_to_whole_yen(self):
        assert LineItemsGuard(amount_format="decimal").verify(checkout("JPY", "99.5", "100", "100")).verified is True

    def test_unknown_currency_is_unverifiable(self):
        assert LineItemsGuard(amount_format="decimal").verify(checkout("XYZ", 1, 1, 1)).status == TrustStatus.UNVERIFIABLE

    @pytest.mark.parametrize("price", ["NaN", "Infinity", "abc", True])
    def test_non_numeric_price_is_refused(self, price):
        assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", price, 1, 1)).verified is False

    def test_verify_item(self):
        guard = LineItemsGuard(amount_format="decimal")
        assert guard.verify_item(D("0.125"), 1, D("0.125")).verified is True
        assert guard.verify_item(D("0.125"), 1, D("0.13")).verified is True
        assert guard.verify_item(D("0.125"), 1, D("0.12")).verified is False
        assert guard.verify_item(D("0.1234"), 10, D("1.234"), currency="KWD").verified is True
        assert guard.verify_item(D("0.12345"), 10, D("1.235"), currency="KWD").verified is True
        assert guard.verify_item(D("0.12345"), 10, D("1.234"), currency="KWD").verified is False
        assert guard.verify_item(D("1"), 1, D("1"), currency="XYZ").status == TrustStatus.UNVERIFIABLE


class TestOneRoundingMode:
    def test_discount_and_fee_agree_on_ten_percent_of_11_25(self):
        for claim, ok in [("1.125", False), ("1.13", True), ("1.12", False)]:
            disc = DiscountGuard().verify_percentage_discount(D("11.25"), D(claim), D("10")).verified
            fee = FeeGuard().verify_service_fee(D("11.25"), D(claim), D("10")).verified
            tip = TipGuard().verify_percentage_tip(D("11.25"), D(claim), D("10")).verified
            refund = RefundGuard().verify_partial_refund(D("11.25"), D(claim), D("10")).verified
            assert (disc, fee, tip, refund) == (ok, ok, ok, ok), claim

    def test_guards_agree_on_random_cases(self):
        rng = random.Random(50)
        for _ in range(3000):
            currency = rng.choice([None, "USD", "KWD", "JPY", "CLF"])
            places = 2 if currency is None else minor_units_for(currency)
            base = D(rng.randint(0, 10**7)).scaleb(-places)
            pct = D(rng.randint(0, 10000)).scaleb(-2)
            exact = base * pct / 100
            claim = rng.choice([
                round_money(exact, places),
                exact,
                round_money(exact, places) + D(1).scaleb(-places),
                round_money(exact, places + 1),
                exact.quantize(D(1).scaleb(-places), rounding=decimal.ROUND_HALF_EVEN),
            ])
            want = claim == round_money(exact, places)
            verdicts = {
                DiscountGuard(currency).verify_percentage_discount(base, claim, pct).verified,
                FeeGuard(currency).verify_service_fee(base, claim, pct).verified,
                TipGuard(currency).verify_percentage_tip(base, claim, pct).verified,
                RefundGuard(currency).verify_partial_refund(base, claim, pct).verified,
            }
            assert verdicts == {want}, (currency, base, pct, claim)

    def test_guards_take_a_currency(self):
        assert FeeGuard("KWD").verify_service_fee(D("11.25"), D("1.125"), D("10")).verified is True
        assert FeeGuard("JPY").verify_service_fee(D("1125"), D("113"), D("10")).verified is True
        assert TipGuard("JPY").verify_percentage_tip(D("1125"), D("112.5"), D("10")).verified is False
        for cls in (DiscountGuard, FeeGuard, TipGuard, RefundGuard):
            with pytest.raises(ValueError):
                cls("XYZ")
            with pytest.raises(ValueError):
                cls("КWD")

    def test_full_refund_is_not_rounded(self):
        guard = RefundGuard()
        assert guard.verify_full_refund(D("100.00"), D("100.00")).verified is True
        assert guard.verify_full_refund(D("100.00"), D("100.004")).verified is False
        assert guard.verify_full_refund(D("100.004"), D("100.00")).verified is False
        assert guard.verify_full_refund(D("100.004"), D("100.004")).verified is False
        assert RefundGuard("KWD").verify_full_refund(D("100.004"), D("100.004")).verified is True

    def test_tax_reversal_rounds_half_up(self):
        assert RefundGuard().verify_tax_reversal(D("2.25"), D("1.13"), D("50")).verified is True
        assert RefundGuard().verify_tax_reversal(D("2.25"), D("1.12"), D("50")).verified is False


class TestReviewFollowUps:
    """Cases raised in review of #67."""

    def test_custom_codes_cannot_change_iso_minor_units(self):
        assert CurrencyGuard({"JPY"}).verify(totals("JPY", 1.25)).verified is False
        assert CurrencyGuard({"JPY": 0}).verify(totals("JPY", 125)).verified is True
        with pytest.raises(ValueError, match="cannot change"):
            CurrencyGuard({"JPY": 2})
        with pytest.raises(ValueError, match="cannot change"):
            CurrencyGuard({"kwd": 2})

    @pytest.mark.parametrize("value", ["Infinity", "-Infinity", "NaN", "sNaN"])
    def test_non_finite_amounts_never_fit(self, value):
        assert fits_minor_units(D(value), 2) is False
        co = checkout("USD", 1, value, value)
        assert MoneyGuard(amount_format="decimal").verify(co).verified is False
        assert UCPVerifier(amount_format="decimal").verify_checkout(co).verified is False

    def test_non_finite_full_refund_is_refused(self):
        assert RefundGuard().verify_full_refund(D("Infinity"), D("Infinity")).verified is False

    @pytest.mark.parametrize("prec", [1, 3, 4])
    def test_callers_low_precision_context_changes_nothing(self, prec):
        with decimal.localcontext() as ctx:
            ctx.prec = prec
            ctx.rounding = decimal.ROUND_DOWN
            assert MoneyGuard(amount_format="decimal").verify(checkout("USD", 11.25, "11.25", "11.20")).verified is False
            assert MoneyGuard(amount_format="decimal").verify(checkout("USD", 11.25, "11.25", "11.25")).verified is True
            assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", "11.25", "11.20", "11.20")).verified is False
            assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", "11.25", "11.25", "11.25")).verified is True
            assert LineItemsGuard(amount_format="decimal").verify_item(D("11.25"), 1, D("11.20")).verified is False
            guard = MoneyGuard(amount_format="decimal")
            assert guard.verify_tax_rate(D("12.345"), D("1.234"), D("0.1"), currency="KWD").verified is False
            assert guard.verify_tax_rate(D("12.345"), D("1.235"), D("0.1"), currency="KWD").verified is True
            assert CurrencyGuard().verify_conversion(
                D("12.345"), "USD", "KWD", D("3.801"), D("0.30791")).verified is True
            assert DiscountGuard().verify_percentage_discount(D("11.25"), D("1.13"), D("10")).verified is True
            # 0.04 + 12.5 km × 1.25 = 15.665
            assert FeeGuard().verify_delivery_fee(D("15.67"), D("12.5"), D("1.25"), D("0.04")).verified is True
            assert FeeGuard().verify_delivery_fee(D("15.66"), D("12.5"), D("1.25"), D("0.04")).verified is False
            assert RefundGuard().verify_partial_refund(D("11.25"), D("1.13"), D("10")).verified is True

    def test_arithmetic_that_would_lose_digits_is_refused_instead(self):
        # Rounded to 1000 digits, the subtotal would equal the claimed total.
        # As text this long they are refused before any arithmetic, as the
        # Express middleware refuses them; a Python caller can still pass
        # them as Decimals.
        text_result = MoneyGuard(amount_format="decimal").verify(
            checkout("USD", 1, "1" + "0" * 1200 + ".01", "1" + "0" * 1200 + ".00"))
        assert text_result.status == TrustStatus.FAILED
        assert "not plain decimal text" in text_result.error
        subtotal = D("1" + "0" * 1200 + ".01")
        total = D("1" + "0" * 1200 + ".00")
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout("USD", 1, subtotal, total))
        assert result.verified is False
        result = MoneyGuard(amount_format="decimal").verify(checkout("USD", 1, subtotal, total))
        assert result.status == TrustStatus.FAILED
        assert "too many digits" in result.error
        # A line priced past 1000 digits, and lines adding up past it.
        for lines in ([{"id": "a", "price": subtotal}],
                      [{"id": "a", "price": D("1" + "0" * 1200)}, {"id": "b", "price": 1}]):
            co = {**checkout("USD", 1, subtotal, total), "line_items": lines}
            result = LineItemsGuard(amount_format="decimal").verify(co)
            assert result.status == TrustStatus.FAILED
            assert "too" in result.error

    def test_low_precision_context_does_not_touch_fulfillment_minus_discount(self):
        co = checkout("USD", 10, "10.00", "14.25")
        co["totals"][1:1] = [{"type": "fulfillment", "amount": "5.25"}, {"type": "discount", "amount": "1.00"}]
        co.update(shipping={"method": "ground", "amount": "5.25"},
                  discounts={"codes": ["SAVE1"], "applied": [{"code": "SAVE1", "amount": "1.00"}]})
        with decimal.localcontext() as ctx:
            ctx.prec = 1
            assert MoneyGuard(amount_format="decimal").verify(co).verified is True

    def test_fixed_discount_precision(self):
        assert DiscountGuard("JPY").verify_fixed_discount(D("100"), D("1.5")).verified is False
        assert DiscountGuard("JPY").verify_fixed_discount(D("100"), D("2")).verified is True
        assert DiscountGuard().verify_fixed_discount(D("100"), D("1.005")).verified is False

    def test_discount_checkout_uses_its_currency(self):
        co = {"currency": "JPY", "totals": [{"type": "subtotal", "amount": 100}, {"type": "discount", "amount": 1.5}]}
        assert DiscountGuard().verify(co).verified is False
        co = {"currency": "KWD", "totals": [{"type": "subtotal", "amount": 1}, {"type": "discount", "amount": "0.005"}]}
        assert DiscountGuard().verify(co).verified is True
        co = {"currency": "XYZ", "totals": [{"type": "subtotal", "amount": 1}, {"type": "discount", "amount": 0}]}
        assert DiscountGuard().verify(co).status == TrustStatus.UNVERIFIABLE

    @pytest.mark.parametrize("fee", ["1.5", "299.5"])
    def test_platform_fee_precision(self, fee):
        assert FeeGuard("JPY").verify_platform_fee(D(fee), D("1000")).verified is False
        assert FeeGuard("JPY").verify_platform_fee(D("299"), D("1000")).verified is True

    def test_fee_checkout_uses_its_currency(self):
        no_subtotal = {"currency": "JPY", "totals": [{"type": "fee", "amount": 1.5}]}
        assert FeeGuard().verify(no_subtotal).verified is False
        with_subtotal = {"currency": "JPY", "totals": [{"type": "subtotal", "amount": 100}, {"type": "fee", "amount": 1.5}]}
        assert FeeGuard().verify(with_subtotal).verified is False
        kwd = {"currency": "KWD", "totals": [{"type": "fee", "amount": "0.005"}]}
        assert FeeGuard().verify(kwd).verified is True
        assert FeeGuard().verify({"currency": "XAU", "totals": []}).status == TrustStatus.UNVERIFIABLE

    def test_tip_bounds_precision(self):
        assert TipGuard("JPY").verify_tip_bounds(D("1.5"), D("100")).verified is False
        assert TipGuard("JPY").verify_tip_bounds(D("15"), D("100")).verified is True
        co = {"currency": "JPY", "totals": [{"type": "subtotal", "amount": 100}, {"type": "tip", "amount": 1.5}]}
        assert TipGuard().verify(co).verified is False
        co = {"currency": "KWD", "totals": [{"type": "subtotal", "amount": 1}, {"type": "tip", "amount": "0.005"}]}
        assert TipGuard().verify(co).verified is True
        assert TipGuard().verify({"currency": "XYZ", "totals": []}).status == TrustStatus.UNVERIFIABLE


class TestAmountText:
    @pytest.mark.parametrize(
        "text",
        ["1_000", "\u0661\u0660", "\uff11\uff10", " 10", "10 ", "1\t0", "10\n", "1,000",
         "1\u00a0000", "0x10", "", "+", ".", "1e", "\u200b10", "+-1", "1e5e5", "1..0", "--1",
         "Infinity", "NaN", "inf"],
    )
    def test_only_ascii_decimal_text_is_an_amount(self, text):
        assert to_amount(text) is None
        assert CurrencyGuard().verify(totals("USD", text)).verified is False
        assert LineItemsGuard(amount_format="decimal").verify(checkout("USD", text, 10, 10)).verified is False
        result = MoneyGuard(amount_format="decimal").verify(checkout("USD", 1, text, text))
        assert result.verified is False
        assert "Invalid amount" in result.error
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout("USD", 1, text, text)).verified is False

    @pytest.mark.parametrize(("text", "value"), [("10", "10"), ("10.", "10"), (".5", "0.5"), ("+1", "1"),
                                                 ("-1.25", "-1.25"), ("1e2", "100"), ("1E-2", "0.01")])
    def test_plain_decimal_text_is_read(self, text, value):
        assert to_amount(text) == D(value)

    # The Express middleware refuses text longer than 64 characters or written
    # with an exponent beyond ±64; the Python guards refuse the same text, so
    # both reach the same verdict.
    @pytest.mark.parametrize(("text", "read"), [
        ("0" * 61 + "0.1", True), ("0" * 62 + "0.1", False),
        ("0.1" + "0" * 61, True), ("0.1" + "0" * 62, False),
        ("1e-" + "0" * 60 + "1", True), ("1e-" + "0" * 61 + "1", False),
        ("5e-64", True), ("5e-65", False), ("0.5e-64", True), ("100e-65", False), ("1E+064", True),
        ("1e65", False), ("0e-65", False), ("-" + "0" * 59 + "0.25", True), ("-" + "0" * 60 + "0.25", False),
    ])
    def test_text_is_read_within_the_express_bounds(self, text, read):
        assert (to_amount(text) is not None) is read
        if D(text) <= 1 and D(text) >= 0:
            assert (parse_rate(text) is not None) is read

    @pytest.mark.parametrize(("value", "read"), [(1e-64, True), (1e-65, False), (5e-324, False), (1e64, True),
                                                 (1e65, False), (1e308, False), (0.0825, True)])
    def test_floats_are_read_within_the_express_bounds(self, value, read):
        assert (to_amount(value) is not None) is read

    # Express holds a JSON integer as a float: 10**65 is 1e+65, past the bound.
    @pytest.mark.parametrize(("value", "read"), [(10**64, True), (-(10**64), True), (int("9" * 64), True),
                                                 (int("9" * 65), False), (10**65, False), (-(10**65), False),
                                                 (10**400, False), (10**4000, False), (0, True)])
    def test_integers_are_read_within_the_express_bounds(self, value, read):
        assert (to_amount(value) is not None) is read
        if read:
            assert to_amount(value) == D(value)

    def test_long_text_is_refused_before_it_is_parsed(self, monkeypatch):
        import qwed_ucp.guards._money as money

        def parse(text):
            raise AssertionError(f"parsed {len(text)} characters")
        monkeypatch.setattr(money, "_decimal", parse)
        assert to_amount("1" * 100_000) is None
        assert to_amount("0" * 65) is None

    @pytest.mark.parametrize(("quantity", "verdict"), [(2**53 - 1, TrustStatus.UNVERIFIABLE),
                                                        (2**53, TrustStatus.FAILED), (2**64, TrustStatus.FAILED)])
    def test_a_quantity_past_the_largest_safe_integer_is_refused(self, quantity, verdict):
        co = checkout("USD", "10.00", "10.00", "10.00")
        co["line_items"].append({"id": "sku-2", "quantity": quantity})
        assert LineItemsGuard(amount_format="decimal").verify(co).status == verdict

    @pytest.mark.parametrize(("quantity", "verified"), [
        (2**53 - 1, True), (float(2**53 - 1), True), (D(2**53 - 1), True),
        (2**53, False), (D(2**53), False), (2**64, False), (float(2**53), False), (float(2**60), False),
        (float("inf"), False), (D("Infinity"), False)])
    def test_verify_item_takes_the_same_quantity_bound(self, quantity, verified):
        guard = LineItemsGuard(amount_format="decimal")
        total = D(quantity) * D("0.01") if D(quantity).is_finite() else D(0)
        result = guard.verify_item(D("0.01"), quantity, total)
        assert result.verified is verified
        if not verified:
            assert "is larger than 9007199254740991" in result.error

    @pytest.mark.parametrize("quantity", [float("nan"), D("NaN"), D("sNaN"), True, None])
    def test_verify_item_leaves_other_quantities_to_the_multiplication(self, quantity):
        result = LineItemsGuard(amount_format="decimal").verify_item(D("0.01"), quantity, D("0.03"))
        assert result.verified is False
        assert "is larger than" not in (result.error or "")

    def test_a_decimal_rate_keeps_its_digit_and_exponent_bounds(self):
        assert parse_rate(D("0.1")) == D("0.1")
        assert parse_rate(D("5E-64")) == D("5E-64")
        assert parse_rate(D("5E-65")) is None
        assert parse_rate(D("0." + "1" * 65)) is None

    def test_a_padded_amount_or_rate_is_refused_by_the_guards(self):
        padded = "0" * 60 + "10.00"
        assert to_amount(padded[1:]) == D("10.00")
        result = MoneyGuard(amount_format="decimal").verify(checkout("USD", 10, padded, padded))
        assert result.verified is False
        assert "Invalid amount" in result.error
        co = {**checkout("USD", "10.00", "10.00", "9.00"), "discount_rate": "0" * 62 + "0.1"}
        co["totals"].insert(1, {"type": "discount", "amount": "1.00"})
        assert MoneyGuard(amount_format="decimal").verify(co).status == TrustStatus.UNVERIFIABLE
        co["discount_rate"] = co["discount_rate"][1:]
        assert MoneyGuard(amount_format="decimal").verify(co).verified is True

    @given(st.decimals(min_value=0, max_value=1, places=4), st.integers(0, 80), st.booleans())
    def test_a_rate_padded_to_any_length_is_read_only_within_64_characters(self, rate, width, leading):
        text = str(rate)
        if "e" in text.lower():
            return
        padded = text.rjust(width, "0") if leading else (text if "." in text else text + ".").ljust(width, "0")
        assert (parse_rate(padded) is not None) is (len(padded) <= 64)
        if len(padded) <= 64:
            assert parse_rate(padded) == rate
