"""Line Items Guard - Verifies line item calculations.

Validates that:
- price × quantity = line_total for each item
- Sum of line totals = subtotal
- Quantities are positive integers
"""

from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
from typing import Any, NamedTuple

from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.guards import _ucp
from qwed_ucp.guards._money import (
    DEFAULT_MINOR_UNITS,
    MAX_SAFE_INTEGER,
    as_float,
    exact_mul,
    exact_sum,
    fits_minor_units,
    minor_decimal,
    minor_units_for,
    round_money,
    show,
    show_text,
    to_amount,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable


@dataclass
class LineItemsGuardResult:
    """Result from Line Items Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


class _Line(NamedTuple):
    """One line item's rounded total (None when it cannot be added) and problems."""

    total: Decimal | None = None
    detail: dict | None = None
    errors: tuple[str, ...] = ()
    unproven: str | None = None


def _past_safe_integer(quantity: object) -> bool:
    """Whether a quantity is a number (int, float or Decimal) above 2**53 - 1."""
    if isinstance(quantity, bool) or not isinstance(quantity, (int, float, Decimal)):
        return False
    try:
        return quantity > MAX_SAFE_INTEGER
    except ArithmeticError:  # a Decimal NaN cannot be compared
        return False


class LineItemsGuard:
    """
    Verify line item calculations.
    
    Checks:
    1. Each line item: price × quantity = line_total (if provided)
    2. Sum of all line items = subtotal
    3. Quantities are valid positive integers
    4. Prices are non-negative

    Each line is price × quantity rounded half up to the checkout currency's
    ISO 4217 minor units (2 decimal places when no currency is given). A
    stated line total may be that rounded amount or the exact product. The
    subtotal must fit the minor units and equal the sum of the rounded lines
    exactly; it is never rounded before the comparison. A line with no price
    makes the result UNVERIFIABLE, and a subtotal given twice is refused.

    That is the decimal format (``amount_format="decimal"``). In the minor
    format (the default) amounts are integer minor units, as UCP defines
    them (see ``qwed_ucp.guards._ucp``): a line is ``item.price`` ×
    ``quantity`` × 10^-``item.quantity_unit.scale``, rounded once with the
    context's rounding mode; a line's own ``totals`` must agree with it; and
    exactly one checkout ``subtotal`` must equal the sum of the lines. An
    empty ``line_items`` list adds up to 0; a checkout with no
    ``line_items`` (or ``null``) is FAILED, as UCP requires them.
    """

    def __init__(
        self,
        context: ReadingContext | None = None,
        *,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """Args: as for ``MoneyGuard``."""
        self.context = make_context(
            context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)

    def verify(self, checkout: dict[str, Any]) -> LineItemsGuardResult:
        """
        Verify line items are mathematically consistent.
        
        Args:
            checkout: UCP checkout object with line_items
            
        Returns:
            LineItemsGuardResult with verification status
        """
        result = self._verify(checkout)
        result.details["context"] = self.context.as_dict()
        return result

    def _verify(self, checkout: object) -> LineItemsGuardResult:
        if not isinstance(checkout, dict):
            return LineItemsGuardResult(verified=False, error="Checkout must be a JSON object")
        version = _ucp.version_finding(checkout, self.context)
        if version is not None:
            return LineItemsGuardResult(verified=False, status=version.status, error=version.message)
        if self.context.minor:
            return self._verify_minor(checkout)
        try:
            return self._verify_decimal(checkout)
        except DecimalException:
            # The decimal format's amounts have no bound, and the exact
            # arithmetic refuses to round past 1000 digits.
            return LineItemsGuardResult(verified=False, error="An amount has too many digits to add up exactly")

    def _verify_minor(self, checkout: dict[str, Any]) -> LineItemsGuardResult:
        if checkout.get("line_items") is None:
            # UCP requires line_items: without them the subtotal has no basis.
            return LineItemsGuardResult(verified=False, error="line_items is required: the subtotal has no basis",
                                        details={"item_count": 0})
        check = _ucp.check_lines(checkout, self.context)
        details = {"item_count": len(checkout["line_items"]) if isinstance(checkout["line_items"], list) else 0,
                   "calculated_subtotal": check.calculated_subtotal, "items": check.items}
        # Minor units need no currency to add up, so a contradiction is
        # FAILED whatever the currency; an unknown one leaves the rest unproven.
        if check.errors:
            return LineItemsGuardResult(verified=False, error="; ".join(check.errors),
                                        details={**details, "errors": check.errors})
        currency = checkout.get("currency")
        if currency is None or minor_units_for(currency) is None:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(currency)}",
                details={**details, "currency": currency},
            )
        if check.unproven:
            return LineItemsGuardResult(verified=False, status=TrustStatus.UNVERIFIABLE,
                                        error="; ".join(check.unproven), details={**details, "errors": check.unproven})
        return LineItemsGuardResult(verified=True, details=details)

    def _verify_decimal(self, checkout: dict[str, Any]) -> LineItemsGuardResult:
        """The decimal format qwed-ucp read before 0.7.0."""
        line_items = checkout.get("line_items", [])
        
        if not line_items:
            return LineItemsGuardResult(
                verified=True,
                details={"message": "No line items to verify", "count": 0}
            )

        if not isinstance(line_items, list):
            return LineItemsGuardResult(
                verified=False,
                error="line_items must be a list",
                details={"type": type(line_items).__name__}
            )
        
        currency = checkout.get("currency")
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is None:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(currency)}",
                details={"currency": currency}
            )
        
        errors = []
        unproven = []
        calculated_subtotal = Decimal("0")
        item_details = []

        for i, item in enumerate(line_items):
            line = self._check_line(i, item, units)
            errors.extend(line.errors)
            if line.unproven:
                unproven.append(line.unproven)
            if line.total is not None:
                calculated_subtotal = exact_sum(calculated_subtotal, line.total)
                item_details.append(line.detail)

        errors.extend(self._subtotal_errors(checkout, calculated_subtotal, units, skip_sum=bool(unproven)))

        if errors:
            return LineItemsGuardResult(
                verified=False,
                error="; ".join(errors),
                details={
                    "errors": errors,
                    "item_count": len(line_items),
                    "calculated_subtotal": float(calculated_subtotal),
                    "items": item_details
                }
            )

        if unproven:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error="; ".join(unproven),
                details={
                    "errors": unproven,
                    "item_count": len(line_items),
                    "items": item_details
                }
            )
        
        return LineItemsGuardResult(
            verified=True,
            details={
                "item_count": len(line_items),
                "calculated_subtotal": float(calculated_subtotal),
                "items": item_details
            }
        )

    def _check_line(self, index: int, item: object, units: int) -> _Line:
        """One line: price × quantity, rounded, against its stated total."""
        if not isinstance(item, dict):
            return _Line(errors=(f"Item {index}: not an object",))
        item_id = item.get("id", f"item-{index}")

        # Get price from item or nested item object
        price = item.get("price")
        if price is None and isinstance(item.get("item"), dict):
            price = item["item"].get("price")

        quantity = item.get("quantity")
        if quantity is None:
            quantity = 1  # Default to 1 if not specified
        elif type(quantity) is not int or not 1 <= quantity <= _ucp.MAX_SAFE_INTEGER:
            # Express refuses a quantity past 2**53 - 1: Number.isSafeInteger is false for it.
            return _Line(errors=(f"Item {show_text(item_id)}: quantity must be positive integer, "
                                 f"got {show_text(quantity)}",))

        # A line with no price cannot be added into the subtotal.
        if price is None:
            return _Line(unproven=f"Item {show_text(item_id)}: no price, so the subtotal cannot be checked")

        price_decimal = to_amount(price)
        if price_decimal is None:
            return _Line(errors=(f"Item {show_text(item_id)}: invalid price format ({show_text(price)})",))
        if price_decimal < 0:
            return _Line(errors=(f"Item {show_text(item_id)}: price cannot be negative ({show_text(price)})",))

        try:
            exact_total = exact_mul(price_decimal, Decimal(quantity))
            line_total = round_money(exact_total, units, self.context.rounding_mode)
        except DecimalException:
            # Past the exact context's precision: the line cannot be priced.
            return _Line(errors=(f"Item {show_text(item_id)}: price × quantity is too large to compute",))
        detail = {
            "id": item_id,
            "price": float(price_decimal),
            "quantity": quantity,
            "calculated_total": float(line_total)
        }

        # Check against provided line_total if available
        provided_total = item.get("total")
        if provided_total is None:
            provided_total = item.get("line_total")
        errors = []
        if provided_total is not None:
            provided_decimal = to_amount(provided_total)
            if provided_decimal is None:
                errors.append(f"Item {show_text(item_id)}: invalid line_total format ({show_text(provided_total)})")
            elif provided_decimal not in (line_total, exact_total):
                errors.append(
                    f"Item {show_text(item_id)}: {show_text(price)} ? {quantity} = {line_total}, "
                    f"but line_total shows {show_text(provided_total)}"
                )
        return _Line(total=line_total, detail=detail, errors=tuple(errors))

    def _subtotal_errors(
        self, checkout: dict[str, Any], calculated_subtotal: Decimal, units: int, skip_sum: bool
    ) -> list[str]:
        """The subtotal must be given once and equal the lines exactly.

        The type is compared without case, as the Money Guard reads it, so
        "SUBTOTAL" cannot skip this check. With a line that has no price
        (skip_sum) the sum is not compared.
        """
        totals = checkout.get("totals", [])
        subtotal_entries = [
            t for t in (totals if isinstance(totals, list) else [])
            if isinstance(t, dict) and isinstance(t.get("type"), str) and t["type"].lower() == "subtotal"
        ]
        if len(subtotal_entries) > 1:
            return ["Subtotal appears more than once in totals"]
        if not subtotal_entries or skip_sum:
            return []

        stated = subtotal_entries[0].get("amount")
        provided_subtotal = to_amount(stated)
        if provided_subtotal is None:
            return [f"Subtotal is not a finite number: {show(stated)}"]
        if not fits_minor_units(provided_subtotal, units):
            return [f"Subtotal {stated} has more decimal places than the currency allows ({units})"]
        if calculated_subtotal != provided_subtotal:
            return [
                f"Subtotal mismatch: sum of line items = {calculated_subtotal}, "
                f"but subtotal shows {provided_subtotal}"
            ]
        return []
    
    def verify_item(
        self, 
        price: Decimal, 
        quantity: int, 
        expected_total: Decimal,
        currency: str | None = None,
    ) -> LineItemsGuardResult:
        """
        Verify a single line item calculation.
        
        Args:
            price: Unit price, in the guard's amount format (minor units by
                default)
            quantity: Number of items
            expected_total: Expected line total: price × quantity, either
                exact or rounded with the context's rounding mode to a whole
                minor unit (in the decimal format, to the currency's minor
                units)
            currency: ISO 4217 code (2 decimal places when omitted, in the
                decimal format)
            
        Returns:
            LineItemsGuardResult
        """
        result = self._verify_item(price, quantity, expected_total, currency)
        result.details["context"] = self.context.as_dict()
        return result

    def _verify_item(self, price: Decimal, quantity: int, expected_total: Decimal,
                     currency: str | None) -> LineItemsGuardResult:
        if self.context.minor:
            for name, value, least in (("price", price, 0), ("quantity", quantity, 1),
                                       ("expected_total", expected_total, 0)):
                number = minor_decimal(value)
                if number is None or number < least:
                    return LineItemsGuardResult(
                        verified=False,
                        error=f"{name} {show(value)} is not an integer from {least} to {MAX_SAFE_INTEGER}",
                        details={name: show(value)},
                    )
        elif _past_safe_integer(quantity):
            # The same bound the checkout's lines are read within.
            return LineItemsGuardResult(
                verified=False,
                error=f"quantity {show(quantity)} is larger than {MAX_SAFE_INTEGER}",
                details={"quantity": show(quantity)},
            )
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is not None and self.context.minor:
            units = 0
        if units is None:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(currency)}",
                details={"currency": currency}
            )
        try:
            exact = exact_mul(price, Decimal(quantity))
            calculated = round_money(exact, units, self.context.rounding_mode)
        except (DecimalException, TypeError, ValueError):
            return LineItemsGuardResult(verified=False, error="price × quantity cannot be computed exactly",
                                        details={"price": show(price), "quantity": show(quantity)})
        expected = expected_total
        
        if expected in (calculated, exact):
            return LineItemsGuardResult(
                verified=True,
                details={
                    "price": as_float(price),
                    "quantity": quantity,
                    "calculated": as_float(calculated)
                }
            )
        else:
            return LineItemsGuardResult(
                verified=False,
                error=f"{show_text(price)} × {show_text(quantity)} = {show_text(calculated)}, not {show_text(expected)}",
                details={
                    "price": as_float(price),
                    "quantity": quantity,
                    "calculated": as_float(calculated),
                    "expected": as_float(expected),
                    "difference": as_float(calculated - expected)
                }
            )
