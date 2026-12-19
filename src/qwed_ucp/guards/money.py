"""Money Guard - Verifies mathematical calculations in UCP transactions.

Verifies, with exact Decimal and integer arithmetic:
- Cart subtotals
- Tax calculations
- Discount applications
- Final total accuracy

In the minor format (the default, as UCP defines amounts) the total is the
sum of every other entry, each signed (UCP Total, "Verification"). In the
decimal format qwed-ucp read before 0.7.0 the formula is
    Total = Subtotal - Discount + Fulfillment + Tax + Fee

Every non-zero discount, fulfillment, tax and fee amount is worked out again
from its basis in the checkout; a basis field that is merely present proves
nothing. See ``MoneyGuard`` for the basis each component accepts.
"""

from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
from typing import Any, NamedTuple

from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.guards import _ucp
from qwed_ucp.guards._money import (
    DEFAULT_MINOR_UNITS,
    MAX_SAFE_INTEGER,
    exact_mul,
    exact_sub,
    exact_sum,
    fits_minor_units,
    minor_decimal,
    minor_units_for,
    parse_rate,
    round_money,
    show,
    show_text,
    to_amount,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable


class _InvalidAmount(ValueError):
    """An amount in totals that is missing or is not a finite plain decimal."""

    def __init__(self, total_type: str):
        super().__init__(total_type)
        self.total_type = total_type


# The amounts tax may be charged on, by name. A checkout names one in
# ``tax_basis``; the amount itself is always worked out from ``totals``.
TAX_BASES = (
    "subtotal",
    "subtotal_after_discount",
    "subtotal_after_discount_plus_fulfillment",
)


class _Finding(NamedTuple):
    """A component that is wrong (FAILED) or cannot be checked (UNVERIFIABLE)."""

    status: TrustStatus
    component: str
    message: str


def _failed(component: str, message: str) -> _Finding:
    return _Finding(TrustStatus.FAILED, component, message)


def _unverifiable(component: str, message: str) -> _Finding:
    return _Finding(TrustStatus.UNVERIFIABLE, component, message)


def _given(checkout: dict[str, Any], key: str) -> bool:
    return checkout.get(key) is not None


@dataclass
class MoneyGuardResult:
    """Result from Money Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


class MoneyGuard:
    """
    Verify mathematical calculations in UCP checkout.

    How amounts are read is the guard's ``context`` (see
    ``qwed_ucp.context``): ``amount_format``, ``spec_version`` and
    ``rounding_mode``, from the integrator, never from the checkout.

    **Minor format** (the default): amounts are signed integers in the
    currency's minor units, as UCP 2026-08-25 defines them. The rules are in
    ``qwed_ucp.guards._ucp``:

    * ``totals`` has exactly one ``subtotal`` and one ``total``; other types
      may repeat and are added up. Each amount is an integer within
      ±(2^53 - 1); ``discount`` and ``items_discount`` are negative,
      ``subtotal``, ``fulfillment``, ``tax``, ``fee`` and ``total`` are not.
      A business-defined type needs ``display_text``. ``lines`` add up to
      their entry. Otherwise FAILED.
    * Every entry other than ``total`` adds up to ``total``, else FAILED.
    * Each discount and charge is worked out from its basis, as below; a
      business-defined type has none and is UNVERIFIABLE. ``items_discount``
      is also proven by the line items' own ``items_discount`` entries, and
      ``discounts.applied`` (positive magnitudes) is split between
      ``discount`` and ``items_discount`` by its allocations.
    * A ``ucp.version`` other than the configured ``spec_version`` is
      UNVERIFIABLE; a malformed one is FAILED.

    **Decimal format** (``amount_format="decimal"``), the format before
    0.7.0. The total formula is
        Total = Subtotal - Discount + Fulfillment + Tax + Fee
    and the rest of this docstring describes it. A checkout that declares a
    ``ucp.version`` is UNVERIFIABLE in this format.

    Uses high-precision Decimal arithmetic to avoid floating-point errors.

    Amounts are checked in the checkout currency's ISO 4217 minor units
    (KWD 3, USD 2, JPY 0). Every amount in ``totals`` must fit them, and the
    claimed total must equal the computed total exactly. A checkout with no
    currency is checked at 2 decimal places; one with an unknown currency
    cannot be verified. No amount may be negative, and each total type may
    appear once.

    Each optional component is worked out again from its basis. A component
    that disagrees with its basis is FAILED; a non-zero component with no
    basis this guard can check is UNVERIFIABLE. A basis given for a component
    is checked even when the component is zero or absent (an absent component
    is 0), so a rate cannot be paired with an under-claimed amount.

    Rates are fractions from 0 to 1 (``0.0825`` is 8.25%, ``0.10`` is 10%).
    A rate that is not a finite number in that range is UNVERIFIABLE.
    Computed amounts are rounded to the currency's minor units with the
    context's rounding mode (half up by default); a claim is never rounded.

    * **tax**: ``tax_rate`` (tax = rate × base) and/or ``tax_lines`` /
      ``tax_breakdown``, each a list of ``{"rate", "amount"}`` where every
      line's amount is its rate × base and the amounts add up to the tax.
      The base is named by ``tax_basis``, exactly one of ``TAX_BASES``
      (no other spelling is accepted). Without ``tax_basis`` the base is the
      subtotal, but only when discount, fulfillment and fee are all zero.
    * **discount**: ``discount_rate`` (discount = rate × subtotal) and/or
      ``discounts.applied``, a list of ``{"amount"}`` adding up to the
      discount. A discount may never exceed the subtotal.
    * **fee**: ``fees``, a list of ``{"amount"}`` (or one such object)
      adding up to the fee.
    * **fulfillment**: ``shipping``, a list of ``{"amount"}`` (or one such
      object) adding up to the fulfillment amount.

    Other fields (``discount_code``, ``fee_type``, ``shipping_address``,
    ``tax_details`` and so on) describe a component but prove no amount.
    """
    
    # Precision used when the checkout names no currency (2 decimal places)
    CURRENCY_PRECISION = Decimal("0.01")
    
    # UCP total types
    TOTAL_TYPES = {"subtotal", "tax", "fulfillment", "discount", "fee", "total"}

    # Optional monetary components that require explicit semantic proof before
    # the checkout can be considered verified in the generic trust-boundary path.
    SEMANTIC_PROOF_REQUIRED_TYPES = {"tax", "discount", "fulfillment", "fee"}

    def __init__(
        self,
        context: ReadingContext | None = None,
        *,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """
        Args:
            context: How amounts are read; or give the options below.
            amount_format: ``"minor"`` (default) or ``"decimal"``
            spec_version: UCP version read in the minor format
                (default ``"2026-08-25"``)
            rounding_mode: ``"half_up"`` (default), ``"half_even"``,
                ``"down"`` or ``"up"``
        """
        self.context = make_context(
            context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)

    def verify(self, checkout: dict[str, Any]) -> MoneyGuardResult:
        """
        Verify the mathematical accuracy of checkout totals.
        
        Args:
            checkout: UCP checkout object with 'totals' array
            
        Returns:
            MoneyGuardResult with verification status
        """
        try:
            result = self._verify(checkout)
        except DecimalException:
            # Decimal format only: its amounts have no bound, and the exact
            # arithmetic refuses to round past 1000 digits.
            result = MoneyGuardResult(verified=False, error="An amount has too many digits to add up exactly")
        result.details["context"] = self.context.as_dict()
        return result

    def _verify(self, checkout: object) -> MoneyGuardResult:
        if not isinstance(checkout, dict):
            return MoneyGuardResult(verified=False, error="Checkout must be a JSON object")
        version = _ucp.version_finding(checkout, self.context)
        if version is not None:
            return MoneyGuardResult(verified=False, status=version.status, error=version.message)
        if self.context.minor:
            return self._verify_minor(checkout)
        return self._verify_decimal(checkout)

    def _verify_minor(self, checkout: dict[str, Any]) -> MoneyGuardResult:
        """The minor format: UCP's own rules, then every basis check."""
        currency = checkout.get("currency")
        known = currency is not None and minor_units_for(currency) is not None
        read = _ucp.check_totals(checkout, self.context, known)
        if read.refusal is not None:
            return MoneyGuardResult(
                verified=False, status=read.refusal.status, error=read.refusal.message, details=read.details)
        findings = [_Finding(*f) for f in read.findings]
        return self._verdict(findings, read.expected_total, read.claimed_total, read.details)

    def _verify_decimal(self, checkout: dict[str, Any]) -> MoneyGuardResult:
        """The decimal format qwed-ucp read before 0.7.0."""
        read = self._read_totals(checkout)
        if isinstance(read, MoneyGuardResult):
            return read
        totals_dict, units = read

        subtotal = totals_dict["subtotal"]
        claimed_total = totals_dict["total"]
        discount = totals_dict.get("discount", Decimal("0"))
        fulfillment = totals_dict.get("fulfillment", Decimal("0"))
        tax = totals_dict.get("tax", Decimal("0"))
        fee = totals_dict.get("fee", Decimal("0"))

        findings = [
            *self._check_discount(checkout, subtotal, discount, units),
            *self._check_itemised(checkout, "fulfillment", "shipping", fulfillment, units),
            *self._check_itemised(checkout, "fee", "fees", fee, units),
            *self._check_tax(checkout, subtotal, discount, fulfillment, fee, tax, units),
        ]

        # Calculate expected total using UCP formula
        # Total = Subtotal - Discount + Fulfillment + Tax + Fee
        # Every part fits the minor units, so the sum is exact; it is not
        # rounded, and neither is the claimed total.
        expected_total = exact_sum(subtotal, exact_sub(fulfillment, discount), tax, fee)
        details = {
            "subtotal": str(subtotal),
            "discount": str(discount),
            "fulfillment": str(fulfillment),
            "tax": str(tax),
            "fee": str(fee),
            "expected_total": str(expected_total),
            "claimed_total": str(claimed_total),
            "formula": f"{subtotal} - {discount} + {fulfillment} + {tax} + {fee} = {expected_total}",
        }
        return self._verdict(findings, expected_total, claimed_total, details)

    def _read_totals(self, checkout: dict[str, Any]) -> MoneyGuardResult | tuple[dict[str, Decimal], int]:
        """The parsed totals and the currency's minor units, or the refusal."""
        totals = checkout.get("totals", [])
        refusal = self._shape_refusal(checkout, totals)
        if refusal:
            return refusal

        try:
            totals_dict = self._parse_totals(totals)
        except _InvalidAmount as invalid:
            return MoneyGuardResult(
                verified=False,
                error=f"Invalid amount for {show(invalid.total_type)}: not plain decimal text",
                details={"invalid_type": invalid.total_type, "found_types": sorted({t["type"].lower() for t in totals})}
            )

        for required in ("subtotal", "total"):
            if required not in totals_dict:
                return MoneyGuardResult(
                    verified=False,
                    error=f"Missing '{required}' in totals array",
                    details={"found_types": sorted(totals_dict.keys())}
                )

        currency = checkout.get("currency")
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is None:
            return MoneyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(currency)}",
                details={"currency": currency}
            )
        return self._amount_refusal(totals_dict, currency, units) or (totals_dict, units)

    def _shape_refusal(self, checkout: dict[str, Any], totals: object) -> MoneyGuardResult | None:
        """Refuse totals that are missing, malformed, unknown or given twice."""
        if not totals or not isinstance(totals, list):
            return MoneyGuardResult(
                verified=False,
                error="Missing 'totals' array in checkout",
                details={"checkout_keys": list(checkout.keys())}
            )

        if not all(isinstance(item, dict) and isinstance(item.get("type"), str) for item in totals):
            return MoneyGuardResult(
                verified=False,
                error="Each total must be an object with a text type",
                details={}
            )

        type_list = [item["type"].lower() for item in totals]
        declared_types = set(type_list)
        unsupported_types = sorted(declared_types - self.TOTAL_TYPES)
        if unsupported_types:
            return MoneyGuardResult(
                verified=False,
                error="Unsupported monetary total types require explicit verification basis",
                details={
                    "unsupported_types": unsupported_types,
                    "found_types": sorted(declared_types),
                }
            )

        duplicate_types = sorted({t for t in type_list if type_list.count(t) > 1})
        if duplicate_types:
            return MoneyGuardResult(
                verified=False,
                error=f"Total types appear more than once: {', '.join(duplicate_types)}",
                details={"duplicate_types": duplicate_types}
            )
        return None

    def _amount_refusal(
        self, totals_dict: dict[str, Decimal], currency: object, units: int
    ) -> MoneyGuardResult | None:
        """Refuse amounts finer than the currency allows, or negative."""
        too_precise = sorted(
            total_type
            for total_type, amount in totals_dict.items()
            if not fits_minor_units(amount, units)
        )
        if too_precise:
            return MoneyGuardResult(
                verified=False,
                error=(
                    f"Amounts have more decimal places than {currency or 'the default'} "
                    f"allows ({units}): {', '.join(too_precise)}"
                ),
                details={
                    "currency": currency,
                    "minor_units": units,
                    "too_precise": too_precise,
                }
            )

        negative = sorted(total_type for total_type, amount in totals_dict.items() if amount < 0)
        if negative:
            return MoneyGuardResult(
                verified=False,
                error=f"Amounts cannot be negative: {', '.join(negative)}",
                details={"negative": negative}
            )
        return None

    def _verdict(
        self, findings: list[_Finding], expected_total: Decimal, claimed_total: Decimal, details: dict
    ) -> MoneyGuardResult:
        """A wrong total or component is FAILED; an unchecked component UNVERIFIABLE."""
        failed = [f for f in findings if f.status == TrustStatus.FAILED]
        unproven = [f for f in findings if f.status == TrustStatus.UNVERIFIABLE]
        if findings:
            details["basis_errors"] = [f.message for f in findings]
            details["failed_types"] = sorted({f.component for f in failed})
            details["unproven_types"] = sorted({f.component for f in unproven})

        if expected_total != claimed_total:
            difference = abs(expected_total - claimed_total)
            details["difference"] = str(difference)
            details["formula"] += f" (≠ {claimed_total})"
            return MoneyGuardResult(
                verified=False,
                error=f"Total mismatch: expected {expected_total}, got {claimed_total} (diff: {difference})",
                details=details,
            )

        if failed:
            return MoneyGuardResult(
                verified=False,
                status=TrustStatus.FAILED,
                error="; ".join(f.message for f in failed),
                details=details,
            )

        if unproven:
            return MoneyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error="Monetary components require explicit semantic proof before verification: "
                + "; ".join(f.message for f in unproven),
                details=details,
            )

        return MoneyGuardResult(verified=True, details=details)
    
    def _parse_totals(self, totals: list[dict]) -> dict[str, Decimal]:
        """Parse totals array into a dict with Decimal amounts."""
        result = {}
        for item in totals:
            total_type = item["type"].lower()
            # A missing amount is refused, never read as 0.
            parsed = to_amount(item.get("amount"))
            if parsed is None:
                raise _InvalidAmount(total_type)
            result[total_type] = parsed
        return result

    def _check_amounts(
        self, component: str, label: str, amounts: list[Decimal], claimed: Decimal, units: int
    ) -> list[_Finding]:
        """Itemised amounts must each be payable and add up to the claim."""
        for amount in amounts:
            if amount < 0:
                return [_failed(component, f"{label}: amount {amount} is negative")]
            if not fits_minor_units(amount, units):
                return [_failed(component, f"{label}: amount {amount} has more decimal places than allowed ({units})")]
        total = exact_sum(*amounts)
        if total != claimed:
            return [_failed(component, f"{label} add up to {total}, but {component} is {claimed}")]
        return []

    def _read_items(self, value: object, label: str, component: str) -> tuple[list[Decimal] | None, _Finding | None]:
        """Amounts from a list of {"amount"} objects, or from one such object.

        Returns (None, None) when the value is not an itemised list at all
        (a dict with no "amount", for example), and an UNVERIFIABLE finding
        when an entry cannot be read.
        """
        if isinstance(value, dict):
            if "amount" not in value:
                return None, None
            value = [value]
        if not isinstance(value, list):
            return None, _unverifiable(component, f"{label} must be a list of objects with an amount")
        amounts = []
        for i, entry in enumerate(value):
            amount = to_amount(entry.get("amount")) if isinstance(entry, dict) else None
            if amount is None:
                return None, _unverifiable(component, f"{label}[{i}] has no valid amount")
            amounts.append(amount)
        return amounts, None

    def _check_itemised(
        self, checkout: dict[str, Any], component: str, field_name: str, claimed: Decimal, units: int
    ) -> list[_Finding]:
        """Fee and fulfillment: the itemised amounts must add up to the claim."""
        amounts, problem = (None, None)
        if _given(checkout, field_name):
            amounts, problem = self._read_items(checkout[field_name], field_name, component)
        if problem:
            return [problem]
        if amounts is not None:
            return self._check_amounts(component, field_name, amounts, claimed, units)
        if claimed != 0:
            return [_unverifiable(component, f"{component} {claimed} has no itemised '{field_name}' amounts")]
        return []

    def _check_discount(
        self, checkout: dict[str, Any], subtotal: Decimal, discount: Decimal, units: int
    ) -> list[_Finding]:
        if discount > subtotal:
            return [_failed("discount", f"discount {discount} exceeds subtotal {subtotal}")]

        rate_checked, findings = self._check_discount_rate(checkout, subtotal, discount, units)
        applied_checked, applied_findings = self._check_discounts_applied(checkout, discount, units)
        findings.extend(applied_findings)

        if not (rate_checked or applied_checked or findings) and discount != 0:
            findings.append(_unverifiable(
                "discount", f"discount {discount} has no discount_rate or discounts.applied amounts"))
        return findings

    def _check_discount_rate(
        self, checkout: dict[str, Any], subtotal: Decimal, discount: Decimal, units: int
    ) -> tuple[bool, list[_Finding]]:
        """(whether a discount_rate was given, findings): discount = rate × subtotal."""
        if not _given(checkout, "discount_rate"):
            return False, []
        rate = parse_rate(checkout["discount_rate"])
        if rate is None:
            return True, [_unverifiable(
                "discount", f"discount_rate {show(checkout['discount_rate'])} is not a rate from 0 to 1")]
        expected = round_money(exact_mul(subtotal, rate), units, self.context.rounding_mode)
        if expected != discount:
            return True, [_failed("discount", f"discount at rate {rate} of {subtotal} is {expected}, not {discount}")]
        return True, []

    def _check_discounts_applied(
        self, checkout: dict[str, Any], discount: Decimal, units: int
    ) -> tuple[bool, list[_Finding]]:
        """(whether discounts.applied was checked, findings): its amounts add up to the discount."""
        discounts = checkout.get("discounts")
        if not (isinstance(discounts, dict) and discounts.get("applied") is not None):
            return False, []
        amounts, problem = self._read_items(discounts["applied"], "discounts.applied", "discount")
        if problem is None and amounts is None:
            problem = _unverifiable("discount", "discounts.applied must be a list of objects with an amount")
        if problem:
            return False, [problem]
        return True, self._check_amounts("discount", "discounts.applied", amounts, discount, units)

    def _tax_base(
        self, checkout: dict[str, Any], subtotal: Decimal, discount: Decimal, fulfillment: Decimal, fee: Decimal
    ) -> tuple[Decimal | None, _Finding | None]:
        """The amount tax is charged on, from the base the checkout names."""
        if _given(checkout, "tax_basis"):
            name = checkout["tax_basis"]
            # Exact match only: no case folding, trimming or normalisation.
            if type(name) is not str or name not in TAX_BASES:
                return None, _unverifiable(
                    "tax", f"tax_basis {show(name)} is not one of {', '.join(TAX_BASES)}")
        elif discount == 0 and fulfillment == 0 and fee == 0:
            name = "subtotal"
        else:
            return None, _unverifiable(
                "tax", "tax_basis is required when the checkout has a discount, fulfillment or fee")

        if name == "subtotal":
            return subtotal, None
        if name == "subtotal_after_discount":
            return exact_sub(subtotal, discount), None
        return exact_sum(exact_sub(subtotal, discount), fulfillment), None

    def _check_tax(
        self,
        checkout: dict[str, Any],
        subtotal: Decimal,
        discount: Decimal,
        fulfillment: Decimal,
        fee: Decimal,
        tax: Decimal,
        units: int,
    ) -> list[_Finding]:
        sources = [key for key in ("tax_rate", "tax_lines", "tax_breakdown") if _given(checkout, key)]
        if not sources:
            if tax != 0:
                return [_unverifiable("tax", f"tax {tax} has no tax_rate or tax_lines to check it against")]
            return []

        base, problem = self._tax_base(checkout, subtotal, discount, fulfillment, fee)
        if problem:
            return [problem]

        findings = []
        if "tax_rate" in sources:
            rate = parse_rate(checkout["tax_rate"])
            if rate is None:
                findings.append(_unverifiable("tax", f"tax_rate {show(checkout['tax_rate'])} is not a rate from 0 to 1"))
            else:
                expected = round_money(exact_mul(base, rate), units, self.context.rounding_mode)
                if expected != tax:
                    findings.append(_failed("tax", f"tax at rate {rate} of {base} is {expected}, not {tax}"))

        for key in ("tax_lines", "tax_breakdown"):
            if key in sources:
                findings.extend(self._check_tax_lines(key, checkout[key], base, tax, units))
        return findings

    def _check_tax_lines(self, key: str, lines: object, base: Decimal, tax: Decimal, units: int) -> list[_Finding]:
        """Each line is rate × base; the lines add up to the tax."""
        if not isinstance(lines, list):
            return [_unverifiable("tax", f"{key} must be a list of objects with a rate and an amount")]
        amounts = []
        findings = []
        for i, line in enumerate(lines):
            if not isinstance(line, dict):
                return [_unverifiable("tax", f"{key}[{i}] is not an object with a rate and an amount")]
            rate = parse_rate(line.get("rate"))
            amount = to_amount(line.get("amount"))
            if rate is None or amount is None:
                return [_unverifiable("tax", f"{key}[{i}] needs a rate from 0 to 1 and a valid amount")]
            expected = round_money(exact_mul(base, rate), units, self.context.rounding_mode)
            if expected != amount:
                findings.append(_failed("tax", f"{key}[{i}] at rate {rate} of {base} is {expected}, not {amount}"))
            amounts.append(amount)
        return findings + self._check_amounts("tax", key, amounts, tax, units)
    
    def _minor_tax_inputs(self, subtotal: object, tax_amount: object, rate: object) -> MoneyGuardResult | None:
        """verify_tax_rate's inputs in the minor format: amounts as integers
        of minor units, the rate as a fraction from 0 to 1. None when fine."""
        for name, value in (("subtotal", subtotal), ("tax_amount", tax_amount)):
            number = minor_decimal(value)
            if number is None or number < 0:
                return MoneyGuardResult(
                    verified=False,
                    error=f"{name} {show(value)} is not an integer of minor units from 0 to {MAX_SAFE_INTEGER}",
                    details={name: show(value), "context": self.context.as_dict()},
                )
        if parse_rate(rate) is None:
            return MoneyGuardResult(
                verified=False,
                error=f"tax rate {show(rate)} is not a fraction from 0 to 1",
                details={"tax_rate": show(rate), "context": self.context.as_dict()},
            )
        return None

    def verify_tax_rate(
        self, 
        subtotal: Decimal, 
        tax_amount: Decimal, 
        expected_rate: Decimal,
        currency: str | None = None,
    ) -> MoneyGuardResult:
        """
        Verify that tax was calculated at the correct rate.
        
        Args:
            subtotal: Pre-tax subtotal, in the guard's amount format (minor
                units by default: 10000 is 100.00 USD)
            tax_amount: Claimed tax amount, in the same format
            expected_rate: Expected tax rate (e.g., 0.0825 for 8.25%)
            currency: ISO 4217 code. The tax is rounded with the context's
                rounding mode to a whole minor unit; in the decimal format, to
                the currency's minor units (2 decimal places when omitted)
            
        Returns:
            MoneyGuardResult with verification status
        """
        refusal = self._minor_tax_inputs(subtotal, tax_amount, expected_rate) if self.context.minor else None
        if refusal is not None:
            return refusal
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is not None and self.context.minor:
            units = 0
        if units is None:
            return MoneyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(currency)}",
                details={"currency": currency, "context": self.context.as_dict()}
            )
        try:
            expected_tax = round_money(exact_mul(subtotal, expected_rate), units, self.context.rounding_mode)
        except (DecimalException, TypeError, ValueError):
            return MoneyGuardResult(
                verified=False,
                error="subtotal × rate cannot be computed exactly",
                details={"subtotal": show(subtotal), "tax_rate": show(expected_rate), "context": self.context.as_dict()},
            )
        
        if expected_tax == tax_amount:
            return MoneyGuardResult(
                verified=True,
                details={
                    "subtotal": show_text(subtotal),
                    "tax_rate": show_text(expected_rate),
                    "expected_tax": show_text(expected_tax),
                    "claimed_tax": show_text(tax_amount),
                    "context": self.context.as_dict(),
                }
            )
        else:
            return MoneyGuardResult(
                verified=False,
                error=(f"Tax rate mismatch: {show_text(expected_rate * 100)}% of {show_text(subtotal)} "
                       f"should be {show_text(expected_tax)}, not {show_text(tax_amount)}"),
                details={
                    "subtotal": show_text(subtotal),
                    "tax_rate": show_text(expected_rate),
                    "expected_tax": show_text(expected_tax),
                    "claimed_tax": show_text(tax_amount),
                    "difference": show_text(abs(expected_tax - tax_amount)),
                    "context": self.context.as_dict(),
                }
            )
