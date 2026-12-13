"""Line Items Guard - Verifies line item calculations.

Validates that:
- price × quantity = line_total for each item
- Sum of line totals = subtotal
- Quantities are positive integers
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from qwed_ucp.guards._money import (
    DEFAULT_MINOR_UNITS,
    exact_mul,
    exact_sum,
    fits_minor_units,
    minor_units_for,
    round_money,
    to_amount,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status


@dataclass
class LineItemsGuardResult:
    """Result from Line Items Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)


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
    exactly; it is never rounded before the comparison.
    """
    
    def verify(self, checkout: dict[str, Any]) -> LineItemsGuardResult:
        """
        Verify line items are mathematically consistent.
        
        Args:
            checkout: UCP checkout object with line_items
            
        Returns:
            LineItemsGuardResult with verification status
        """
        line_items = checkout.get("line_items", [])
        
        if not line_items:
            return LineItemsGuardResult(
                verified=True,
                details={"message": "No line items to verify", "count": 0}
            )
        
        currency = checkout.get("currency")
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is None:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {currency!r}",
                details={"currency": currency}
            )
        
        errors = []
        calculated_subtotal = Decimal("0")
        item_details = []
        
        for i, item in enumerate(line_items):
            item_id = item.get("id", f"item-{i}")
            quantity = item.get("quantity")
            
            # Get price from item or nested item object
            price = item.get("price")
            if price is None and "item" in item:
                price = item["item"].get("price")
            
            # Validate quantity
            if quantity is not None:
                if not isinstance(quantity, int) or quantity < 1:
                    errors.append(f"Item {item_id}: quantity must be positive integer, got {quantity}")
                    continue
            else:
                quantity = 1  # Default to 1 if not specified
            
            # Validate price
            if price is not None:
                price_decimal = to_amount(price)
                if price_decimal is None:
                    errors.append(f"Item {item_id}: invalid price format ({price})")
                    continue
                if price_decimal < 0:
                    errors.append(f"Item {item_id}: price cannot be negative ({price})")
                    continue
                
                # Calculate line total
                exact_total = exact_mul(price_decimal, Decimal(quantity))
                line_total = round_money(exact_total, units)
                calculated_subtotal = exact_sum(calculated_subtotal, line_total)
                
                # Check against provided line_total if available
                provided_total = item.get("total") or item.get("line_total")
                if provided_total is not None:
                    provided_decimal = to_amount(provided_total)
                    if provided_decimal is None:
                        errors.append(f"Item {item_id}: invalid line_total format ({provided_total})")
                    elif provided_decimal not in (line_total, exact_total):
                        errors.append(
                            f"Item {item_id}: {price} × {quantity} = {line_total}, "
                            f"but line_total shows {provided_total}"
                        )
                
                item_details.append({
                    "id": item_id,
                    "price": float(price_decimal),
                    "quantity": quantity,
                    "calculated_total": float(line_total)
                })
        
        # Check subtotal if available
        totals = checkout.get("totals", [])
        subtotal_entry = next(
            (t for t in totals if t.get("type") == "subtotal"), 
            None
        )
        
        if subtotal_entry is not None:
            provided_subtotal = to_amount(subtotal_entry.get("amount"))
            
            if provided_subtotal is None:
                errors.append(f"Subtotal is not a finite number: {subtotal_entry.get('amount')!r}")
            elif not fits_minor_units(provided_subtotal, units):
                errors.append(
                    f"Subtotal {subtotal_entry.get('amount')} has more decimal places "
                    f"than the currency allows ({units})"
                )
            elif calculated_subtotal != provided_subtotal:
                errors.append(
                    f"Subtotal mismatch: sum of line items = {calculated_subtotal}, "
                    f"but subtotal shows {provided_subtotal}"
                )
        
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
        
        return LineItemsGuardResult(
            verified=True,
            details={
                "item_count": len(line_items),
                "calculated_subtotal": float(calculated_subtotal),
                "items": item_details
            }
        )
    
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
            price: Unit price
            quantity: Number of items
            expected_total: Expected line total: price × quantity, either
                exact or rounded half up to the currency's minor units
            currency: ISO 4217 code (2 decimal places when omitted)
            
        Returns:
            LineItemsGuardResult
        """
        units = DEFAULT_MINOR_UNITS if currency is None else minor_units_for(currency)
        if units is None:
            return LineItemsGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {currency!r}",
                details={"currency": currency}
            )
        exact = exact_mul(price, Decimal(quantity))
        calculated = round_money(exact, units)
        expected = expected_total
        
        if expected in (calculated, exact):
            return LineItemsGuardResult(
                verified=True,
                details={
                    "price": float(price),
                    "quantity": quantity,
                    "calculated": float(calculated)
                }
            )
        else:
            return LineItemsGuardResult(
                verified=False,
                error=f"{price} × {quantity} = {calculated}, not {expected}",
                details={
                    "price": float(price),
                    "quantity": quantity,
                    "calculated": float(calculated),
                    "expected": float(expected),
                    "difference": float(calculated - expected)
                }
            )
