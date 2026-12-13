"""Money Guard - Verifies mathematical calculations in UCP transactions.

Uses QWED's MathEngine (SymPy) to verify:
- Cart subtotals
- Tax calculations
- Discount applications
- Final total accuracy

UCP Total Formula (from total.json):
    Total = Subtotal - Discount + Fulfillment + Tax + Fee
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from qwed_ucp.guards._money import (
    DEFAULT_MINOR_UNITS,
    exact_mul,
    exact_sub,
    exact_sum,
    fits_minor_units,
    minor_units_for,
    round_money,
    to_amount,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status


class _InvalidAmount(ValueError):
    """A string amount in totals that is not plain ASCII decimal text."""

    def __init__(self, total_type: str):
        super().__init__(total_type)
        self.total_type = total_type


@dataclass
class MoneyGuardResult:
    """Result from Money Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)


class MoneyGuard:
    """
    Verify mathematical calculations in UCP checkout.
    
    Implements the UCP total formula:
        Total = Subtotal - Discount + Fulfillment + Tax + Fee
    
    Uses high-precision Decimal arithmetic to avoid floating-point errors.

    Amounts are checked in the checkout currency's ISO 4217 minor units
    (KWD 3, USD 2, JPY 0). Every amount in ``totals`` must fit them, and the
    claimed total must equal the computed total exactly. A checkout with no
    currency is checked at 2 decimal places; one with an unknown currency
    cannot be verified.
    """
    
    # Precision used when the checkout names no currency (2 decimal places)
    CURRENCY_PRECISION = Decimal("0.01")
    
    # UCP total types
    TOTAL_TYPES = {"subtotal", "tax", "fulfillment", "discount", "fee", "total"}

    # Optional monetary components that require explicit semantic proof before
    # the checkout can be considered verified in the generic trust-boundary path.
    SEMANTIC_PROOF_REQUIRED_TYPES = {"tax", "discount", "fulfillment", "fee"}
    
    def verify(self, checkout: dict[str, Any]) -> MoneyGuardResult:
        """
        Verify the mathematical accuracy of checkout totals.
        
        Args:
            checkout: UCP checkout object with 'totals' array
            
        Returns:
            MoneyGuardResult with verification status
        """
        # Extract totals array
        totals = checkout.get("totals", [])
        
        if not totals:
            return MoneyGuardResult(
                verified=False,
                error="Missing 'totals' array in checkout",
                details={"checkout_keys": list(checkout.keys())}
            )
        
        declared_types = {
            str(item.get("type", "")).lower()
            for item in totals
            if isinstance(item, dict)
        }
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

        # Parse totals into a dict
        try:
            totals_dict = self._parse_totals(totals)
        except _InvalidAmount as invalid:
            return MoneyGuardResult(
                verified=False,
                error=f"Invalid amount for {invalid.total_type!r}: not plain decimal text",
                details={"invalid_type": invalid.total_type, "found_types": sorted(declared_types)}
            )

        subtotal = totals_dict.get("subtotal")
        claimed_total = totals_dict.get("total")

        if subtotal is None:
            return MoneyGuardResult(
                verified=False,
                error="Missing 'subtotal' in totals array",
                details={"found_types": sorted(totals_dict.keys())}
            )
        
        if claimed_total is None:
            return MoneyGuardResult(
                verified=False,
                error="Missing 'total' in totals array",
                details={"found_types": sorted(totals_dict.keys())}
            )

        currency = checkout.get("currency")
        if currency is None:
            units = DEFAULT_MINOR_UNITS
        else:
            units = minor_units_for(currency)
            if units is None:
                return MoneyGuardResult(
                    verified=False,
                    status=TrustStatus.UNVERIFIABLE,
                    error=f"Unknown currency code: {currency!r}",
                    details={"currency": currency}
                )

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
        
        unproven_types = sorted(
            total_type
            for total_type in self.SEMANTIC_PROOF_REQUIRED_TYPES
            if self._requires_semantic_basis(totals_dict, total_type)
            and not self._has_semantic_basis(checkout, total_type)
        )
        if unproven_types:
            return MoneyGuardResult(
                verified=False,
                error="Monetary components require explicit semantic proof before verification",
                details={
                    "unproven_types": unproven_types,
                    "found_types": sorted(totals_dict.keys()),
                }
            )

        discount = totals_dict.get("discount", Decimal("0"))
        fulfillment = totals_dict.get("fulfillment", Decimal("0"))
        tax = totals_dict.get("tax", Decimal("0"))
        fee = totals_dict.get("fee", Decimal("0"))
        
        # Calculate expected total using UCP formula
        # Total = Subtotal - Discount + Fulfillment + Tax + Fee
        # Every part fits the minor units, so the sum is exact; it is not
        # rounded, and neither is the claimed total.
        expected_total = exact_sum(subtotal, exact_sub(fulfillment, discount), tax, fee)
        
        if expected_total == claimed_total:
            return MoneyGuardResult(
                verified=True,
                details={
                    "subtotal": str(subtotal),
                    "discount": str(discount),
                    "fulfillment": str(fulfillment),
                    "tax": str(tax),
                    "fee": str(fee),
                    "expected_total": str(expected_total),
                    "claimed_total": str(claimed_total),
                    "formula": f"{subtotal} - {discount} + {fulfillment} + {tax} + {fee} = {expected_total}"
                }
            )
        else:
            difference = abs(expected_total - claimed_total)
            return MoneyGuardResult(
                verified=False,
                error=f"Total mismatch: expected {expected_total}, got {claimed_total} (diff: {difference})",
                details={
                    "subtotal": str(subtotal),
                    "discount": str(discount),
                    "fulfillment": str(fulfillment),
                    "tax": str(tax),
                    "fee": str(fee),
                    "expected_total": str(expected_total),
                    "claimed_total": str(claimed_total),
                    "difference": str(difference),
                    "formula": f"{subtotal} - {discount} + {fulfillment} + {tax} + {fee} = {expected_total} (≠ {claimed_total})"
                }
            )
    
    def _parse_totals(self, totals: list[dict]) -> dict[str, Decimal]:
        """Parse totals array into a dict with Decimal amounts."""
        result = {}
        for item in totals:
            total_type = item.get("type", "").lower()
            amount = item.get("amount", 0)
            
            # Convert to Decimal for precision
            if isinstance(amount, (int, float)):
                result[total_type] = Decimal(str(amount))
            elif isinstance(amount, str):
                parsed = to_amount(amount)
                if parsed is None:
                    raise _InvalidAmount(total_type)
                result[total_type] = parsed
            elif isinstance(amount, Decimal):
                result[total_type] = amount
        
        return result

    def _has_semantic_basis(self, checkout: dict[str, Any], total_type: str) -> bool:
        """Check whether an optional monetary component has explicit basis data.

        The generic MoneyGuard path must fail closed when tax/discount/fee/
        fulfillment amounts are present without supporting proof context.
        """
        basis_fields_by_type = {
            "tax": {"tax_rate", "tax_basis", "tax_breakdown", "tax_lines", "tax_details"},
            "discount": {"discount_code", "discounts", "discount_breakdown", "discount_details", "discount_rate"},
            "fee": {"fee_type", "fee_breakdown", "fee_details", "fees"},
            "fulfillment": {"fulfillment_method", "shipping", "shipping_address", "fulfillment_details", "delivery"},
        }

        basis_fields = basis_fields_by_type.get(total_type, set())
        for field_name in basis_fields:
            value = checkout.get(field_name)
            if value is None:
                continue
            if isinstance(value, (list, dict, str)) and len(value) == 0:
                continue
            if not bool(value):
                continue
            return True

        return False

    def _requires_semantic_basis(self, totals_dict: dict[str, Decimal], total_type: str) -> bool:
        """Determine whether a monetary component needs explicit basis proof.

        Zero-valued optional components are treated as absent for the generic
        MoneyGuard path and do not require semantic-basis metadata.
        """
        amount = totals_dict.get(total_type)
        if amount is None:
            return False
        return amount != 0
    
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
            subtotal: Pre-tax subtotal
            tax_amount: Claimed tax amount
            expected_rate: Expected tax rate (e.g., 0.0825 for 8.25%)
            currency: ISO 4217 code; the tax is rounded half up to its minor
                units (2 decimal places when omitted)
            
        Returns:
            MoneyGuardResult with verification status
        """
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is None:
            return MoneyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {currency!r}",
                details={"currency": currency}
            )
        expected_tax = round_money(exact_mul(subtotal, expected_rate), units)
        
        if expected_tax == tax_amount:
            return MoneyGuardResult(
                verified=True,
                details={
                    "subtotal": str(subtotal),
                    "tax_rate": str(expected_rate),
                    "expected_tax": str(expected_tax),
                    "claimed_tax": str(tax_amount)
                }
            )
        else:
            return MoneyGuardResult(
                verified=False,
                error=f"Tax rate mismatch: {expected_rate * 100}% of {subtotal} should be {expected_tax}, not {tax_amount}",
                details={
                    "subtotal": str(subtotal),
                    "tax_rate": str(expected_rate),
                    "expected_tax": str(expected_tax),
                    "claimed_tax": str(tax_amount),
                    "difference": str(abs(expected_tax - tax_amount))
                }
            )
