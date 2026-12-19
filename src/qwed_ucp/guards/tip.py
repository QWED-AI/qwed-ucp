"""Tip Guard - Verifies tip calculations.

Validates that:
- Percentage tips are calculated correctly (pre or post-tax)
- Tips are within reasonable bounds (0-100% of amount)
- Tip amounts are non-negative

Part of QWED-UCP Deterministic Verification Engine.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from qwed_ucp.guards._money import (
    minor_units_for,
    percent_of,
    precision_error,
    ratio_percent,
    resolve_minor_units,
    round_money,
    show,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable


@dataclass
class TipGuardResult:
    """Result from Tip Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    engine: str = "QWED-Deterministic-v1"
    verification_mode: str = "deterministic"
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


class TipGuard:
    """
    Verify tip calculations in UCP transactions.
    
    Checks:
    1. Pre-tax tip: tip_amount == subtotal × percentage
    2. Post-tax tip: tip_amount == total × percentage
    3. Tip bounds: 0 <= tip_amount <= 100% of base amount
    """
    
    CURRENCY_PRECISION = Decimal("0.01")
    MAX_TIP_PERCENTAGE = Decimal("100")  # 100% max tip

    def __init__(self, currency: str | None = None):
        """
        Args:
            currency: ISO 4217 code whose minor units computed amounts are
                rounded to (half up). Omit it for 2 decimal places.
        """
        self.currency = currency
        self._units = resolve_minor_units(currency)

    def _for_checkout(self, checkout: dict[str, Any]):
        """This guard, or one for the checkout's own currency if it names one.

        Returns None when the checkout names an unknown currency.
        """
        currency = checkout.get("currency")
        if currency is None:
            return self
        units = minor_units_for(currency)
        if units is None:
            return None
        return self if units == self._units else type(self)(currency)
    
    def verify_percentage_tip(
        self,
        subtotal: Decimal,
        tip_amount: Decimal,
        percentage: Decimal
    ) -> TipGuardResult:
        """
        Verify tip calculated as percentage of subtotal (pre-tax).
        
        Args:
            subtotal: Pre-tax subtotal
            tip_amount: Claimed tip amount
            percentage: Tip percentage (e.g., 18 for 18%)
            
        Returns:
            TipGuardResult
        """
        if percentage < 0:
            return TipGuardResult(
                verified=False,
                error=f"Tip percentage cannot be negative: {percentage}%",
                details={"percentage": str(percentage)}
            )
        
        if percentage > self.MAX_TIP_PERCENTAGE:
            return TipGuardResult(
                verified=False,
                error=f"Tip percentage exceeds maximum: {percentage}% > {self.MAX_TIP_PERCENTAGE}%",
                details={"percentage": str(percentage), "max": str(self.MAX_TIP_PERCENTAGE)}
            )
        
        expected_tip = round_money(percent_of(subtotal, percentage), self._units)
        
        actual_tip = tip_amount
        
        if expected_tip == actual_tip:
            return TipGuardResult(
                verified=True,
                details={
                    "subtotal": str(subtotal),
                    "percentage": str(percentage),
                    "expected_tip": str(expected_tip),
                    "actual_tip": str(actual_tip),
                    "tip_type": "pre-tax"
                }
            )
        else:
            return TipGuardResult(
                verified=False,
                error=f"{percentage}% of {subtotal} = {expected_tip}, not {actual_tip}",
                details={
                    "subtotal": str(subtotal),
                    "percentage": str(percentage),
                    "expected_tip": str(expected_tip),
                    "actual_tip": str(actual_tip),
                    "difference": str(abs(expected_tip - actual_tip))
                }
            )
    
    def verify_post_tax_tip(
        self,
        total: Decimal,
        tip_amount: Decimal,
        percentage: Decimal
    ) -> TipGuardResult:
        """
        Verify tip calculated as percentage of total (post-tax).
        
        Args:
            total: Post-tax total (before tip)
            tip_amount: Claimed tip amount
            percentage: Tip percentage (e.g., 20 for 20%)
            
        Returns:
            TipGuardResult
        """
        if percentage < 0:
            return TipGuardResult(
                verified=False,
                error=f"Tip percentage cannot be negative: {percentage}%",
                details={"percentage": str(percentage)}
            )
        
        if percentage > self.MAX_TIP_PERCENTAGE:
            return TipGuardResult(
                verified=False,
                error=f"Tip percentage exceeds maximum: {percentage}% > {self.MAX_TIP_PERCENTAGE}%",
                details={"percentage": str(percentage)}
            )
        
        expected_tip = round_money(percent_of(total, percentage), self._units)
        
        actual_tip = tip_amount
        
        if expected_tip == actual_tip:
            return TipGuardResult(
                verified=True,
                details={
                    "total": str(total),
                    "percentage": str(percentage),
                    "expected_tip": str(expected_tip),
                    "actual_tip": str(actual_tip),
                    "tip_type": "post-tax"
                }
            )
        else:
            return TipGuardResult(
                verified=False,
                error=f"{percentage}% of {total} = {expected_tip}, not {actual_tip}",
                details={
                    "total": str(total),
                    "percentage": str(percentage),
                    "expected_tip": str(expected_tip),
                    "actual_tip": str(actual_tip),
                    "difference": str(abs(expected_tip - actual_tip))
                }
            )
    
    def verify_tip_bounds(
        self,
        tip_amount: Decimal,
        base_amount: Decimal
    ) -> TipGuardResult:
        """
        Verify tip is within reasonable bounds.
        
        Args:
            tip_amount: Claimed tip amount
            base_amount: Base amount (subtotal or total)
            
        Returns:
            TipGuardResult
        """
        if tip_amount < 0:
            return TipGuardResult(
                verified=False,
                error=f"Tip cannot be negative: {tip_amount}",
                details={"tip_amount": str(tip_amount)}
            )
        
        error = precision_error("Tip", tip_amount, self._units)
        if error:
            return TipGuardResult(
                verified=False,
                error=error,
                details={"tip_amount": str(tip_amount), "minor_units": self._units}
            )
        
        max_tip = base_amount  # 100% of base
        
        if tip_amount > max_tip:
            return TipGuardResult(
                verified=False,
                error=f"Tip {tip_amount} exceeds 100% of base amount {base_amount}",
                details={
                    "tip_amount": str(tip_amount),
                    "base_amount": str(base_amount),
                    "max_allowed": str(max_tip)
                }
            )
        
        tip_percentage = ratio_percent(tip_amount, base_amount)
        
        return TipGuardResult(
            verified=True,
            details={
                "tip_amount": str(tip_amount),
                "base_amount": str(base_amount),
                "tip_percentage": str(tip_percentage)
            }
        )
    
    def verify(self, checkout: dict[str, Any]) -> TipGuardResult:
        """
        Verify tip in checkout object.
        
        Args:
            checkout: UCP checkout object with totals including tip
            
        Returns:
            TipGuardResult
        """
        guard = self._for_checkout(checkout)
        if guard is None:
            return TipGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {show(checkout.get('currency'))}",
                details={"currency": checkout.get("currency")}
            )
        totals = checkout.get("totals", [])
        
        tip_entry = next((t for t in totals if t.get("type") == "tip"), None)
        
        if tip_entry is None:
            return TipGuardResult(
                verified=True,
                details={"message": "No tip in checkout"}
            )
        
        tip_amount = Decimal(str(tip_entry.get("amount", 0)))
        
        # Find subtotal for bounds check
        subtotal_entry = next((t for t in totals if t.get("type") == "subtotal"), None)
        
        if subtotal_entry is None:
            return TipGuardResult(
                verified=False,
                error="Tip present but no subtotal to validate against",
                details={"tip_amount": str(tip_amount)}
            )
        
        subtotal = Decimal(str(subtotal_entry.get("amount", 0)))
        
        return guard.verify_tip_bounds(tip_amount, subtotal)
