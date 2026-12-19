"""Currency Guard - Verifies currency consistency and format.

Validates that:
- Currency code is valid ISO 4217
- Currency is consistent across all amounts
- Currency conversions are accurate (if applicable)
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from qwed_ucp.guards._money import (
    MINOR_UNITS,
    custom_minor_units,
    exact_mul,
    fits_minor_units,
    minor_units_for,
    normalize_currency_code,
    round_money,
    show,
    to_amount,
)
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable

# Every ISO 4217 List One payment currency, plus the non-ISO codes earlier
# releases accepted (BTC, ETH, USDT, USDC).
VALID_CURRENCIES = set(MINOR_UNITS)


@dataclass
class CurrencyGuardResult:
    """Result from Currency Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


class CurrencyGuard:
    """
    Verify currency format and consistency.
    
    Checks:
    1. Currency code is valid 3-letter ISO 4217 code
    2. Currency is consistent throughout checkout
    3. Amounts have no more decimal places than the currency's ISO 4217
       minor units (JPY 0, USD 2, KWD 3)
    """
    
    # Currencies that don't use decimal places (ISO 4217 minor units 0)
    ZERO_DECIMAL_CURRENCIES = frozenset(code for code, units in MINOR_UNITS.items() if units == 0)
    
    def __init__(self, custom_currencies: Mapping[str, int] | Iterable[str] | None = None):
        """
        Initialize Currency Guard.
        
        Args:
            custom_currencies: Additional currency codes. A mapping gives each
                code its minor units ({"XYZ": 3}); a set of codes gives each
                one 2 minor units.
        """
        self._custom_units = custom_minor_units(custom_currencies)
        self.valid_currencies = VALID_CURRENCIES | set(self._custom_units)

    def minor_units(self, currency: object) -> int | None:
        """Return the minor units of a currency code, or None if unknown."""
        return minor_units_for(currency, self._custom_units)
    
    def verify(self, checkout: dict[str, Any]) -> CurrencyGuardResult:
        """
        Verify currency in checkout object.
        
        Args:
            checkout: UCP checkout object
            
        Returns:
            CurrencyGuardResult
        """
        currency = checkout.get("currency")
        
        if currency is None:
            return CurrencyGuardResult(
                verified=False,
                error="Currency is required but missing",
                details={}
            )
        
        # Check format: exactly three ASCII letters
        code = normalize_currency_code(currency)
        if code is None or len(code) != 3:
            return CurrencyGuardResult(
                verified=False,
                error=f"Currency must be 3-letter code, got: {show(currency)}",
                details={"currency": currency}
            )
        currency = code
        
        # Check if valid
        units = self.minor_units(currency)
        if units is None:
            return CurrencyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {currency}",
                details={
                    "currency": currency,
                    "suggestion": "Use ISO 4217 3-letter codes like USD, EUR, GBP"
                }
            )
        
        # Check every amount fits the currency's minor units
        totals = checkout.get("totals", [])
        if not isinstance(totals, list):
            return CurrencyGuardResult(
                verified=False,
                error="'totals' must be a list",
                details={"currency": currency}
            )
        
        failure = self._check_amounts(totals, currency, units)
        if failure is not None:
            return failure
        
        return CurrencyGuardResult(
            verified=True,
            details={
                "currency": currency,
                "minor_units": units,
                "is_zero_decimal": units == 0,
                "totals_count": len(totals)
            }
        )
    
    @staticmethod
    def _check_amounts(totals: list, currency: str, units: int) -> "CurrencyGuardResult | None":
        """Return a failure if any total is malformed or too precise for the currency."""
        for total in totals:
            if not isinstance(total, dict):
                return CurrencyGuardResult(
                    verified=False,
                    error=f"Each total must be an object, got {show(total)}",
                    details={"currency": currency}
                )
            raw = total.get("amount")
            if raw is None:
                continue
            amount = to_amount(raw)
            if amount is None:
                return CurrencyGuardResult(
                    verified=False,
                    error=f"Amount is not a finite number: {show(raw)}",
                    details={"currency": currency, "amount": raw, "type": total.get("type")}
                )
            if not fits_minor_units(amount, units):
                return CurrencyGuardResult(
                    verified=False,
                    error=(
                        f"{currency} doesn't use decimal places, but got {raw}"
                        if units == 0
                        else f"{currency} allows {units} decimal places, but got {raw}"
                    ),
                    details={
                        "currency": currency,
                        "minor_units": units,
                        "amount": raw,
                        "type": total.get("type")
                    }
                )
        return None
    
    def verify_conversion(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        converted_amount: Decimal,
        exchange_rate: Decimal
    ) -> CurrencyGuardResult:
        """
        Verify a currency conversion.
        
        Args:
            amount: Original amount
            from_currency: Source currency
            to_currency: Target currency
            converted_amount: Claimed converted amount, in to_currency's
                minor units
            exchange_rate: Exchange rate used
            
        Returns:
            CurrencyGuardResult
        """
        units = self.minor_units(to_currency)
        if units is None:
            return CurrencyGuardResult(
                verified=False,
                status=TrustStatus.UNVERIFIABLE,
                error=f"Unknown currency code: {to_currency}",
                details={"from_currency": from_currency, "to_currency": to_currency}
            )
        
        # Round the computed amount half up to the target currency's minor
        # units; compare the claim as given, without rounding it.
        expected = round_money(exact_mul(amount, exchange_rate), units)
        actual = converted_amount
        
        if expected == actual:
            return CurrencyGuardResult(
                verified=True,
                details={
                    "from_currency": from_currency,
                    "to_currency": to_currency,
                    "original_amount": float(amount),
                    "exchange_rate": float(exchange_rate),
                    "converted_amount": float(actual)
                }
            )
        else:
            return CurrencyGuardResult(
                verified=False,
                error=f"{amount} {from_currency} × {exchange_rate} = {expected} {to_currency}, not {actual}",
                details={
                    "from_currency": from_currency,
                    "to_currency": to_currency,
                    "original_amount": float(amount),
                    "exchange_rate": float(exchange_rate),
                    "expected": float(expected),
                    "actual": float(actual),
                    "difference": float(expected - actual)
                }
            )
