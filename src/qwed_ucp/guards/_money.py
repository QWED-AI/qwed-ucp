"""Shared money rules: ISO 4217 minor units, parsing and rounding.

Every guard that rounds or compares an amount uses these helpers, so all of
them round the same way (half up, away from zero on a tie) and to the same
number of decimal places for a currency.

Rules:

* A currency's minor units come from ISO 4217 List One. A code that is not in
  the table (or in a guard's own custom codes) is unknown, and an amount in an
  unknown currency cannot be verified.
* A computed amount is worked out exactly (never in the caller's decimal
  context) and then rounded half up to the currency's minor units.
* A claimed amount is never rounded before it is compared. A claim with more
  decimal places than the currency allows is refused, because no payment can
  be made in it.
"""

from collections.abc import Iterable, Mapping
from decimal import ROUND_HALF_UP, Context, Decimal, DivisionByZero, Inexact, InvalidOperation, Overflow
from types import MappingProxyType

# ISO 4217 List One, published 2026-09-17 (SIX Financial Information, the ISO
# 4217 maintenance agency). Codes whose minor unit is "N.A." (precious
# metals, SDR, bond units, XTS, XXX, XSU, XUA) are left out: they are not
# payment currencies.
_ISO_4217_BY_UNITS = {
    0: (
        "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF"
    ),
    2: (
        "AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BMD BND BOB BOV BRL "
        "BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CNY COP COU CRC CUP CVE CZK "
        "DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD HKD "
        "HNL HTG HUF IDR ILS INR IRR JMD KES KGS KHR KPW KYD KZT LAK LBP LKR "
        "LRD LSL MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN "
        "NAD NGN NIO NOK NPR NZD PAB PEN PGK PHP PKR PLN QAR RON RSD RUB SAR "
        "SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT "
        "TOP TRY TTD TWD TZS UAH USD USN UYU UZS VED VES WST XAD XCD XCG YER "
        "ZAR ZMW ZWG"
    ),
    3: "BHD IQD JOD KWD LYD OMR TND",
    4: "CLF UYW",
}

ISO_4217_MINOR_UNITS: Mapping[str, int] = MappingProxyType({
    code: units
    for units, codes in _ISO_4217_BY_UNITS.items()
    for code in codes.split()
})

# Codes outside ISO 4217 that earlier releases accepted.
NON_ISO_MINOR_UNITS: Mapping[str, int] = MappingProxyType({
    "BTC": 8,
    "ETH": 18,
    "USDT": 6,
    "USDC": 6,
})

MINOR_UNITS: Mapping[str, int] = MappingProxyType(
    {**ISO_4217_MINOR_UNITS, **NON_ISO_MINOR_UNITS}
)

# The only characters an amount written as text may use. Decimal() alone
# would also read "1_000", " 10 ", "Infinity", Arabic-Indic or fullwidth
# digits, which a payment system downstream may read differently or not at
# all. Decimal() still checks the order ("1e", "+", "." are refused).
_AMOUNT_CHARS = frozenset("0123456789+-.eE")

# Minor units used when a caller gives no currency at all.
DEFAULT_MINOR_UNITS = 2

# Rounding runs in its own context, so a large amount does not hit the
# default 28-digit precision and the rounding mode never depends on the
# caller's decimal context.
_CONTEXT = Context(prec=200, rounding=ROUND_HALF_UP)

# Money arithmetic (sums, products, percentages) runs in a context that is
# never the caller's and that raises instead of rounding, so no digit is lost
# before round_money decides how to round.
_EXACT = Context(prec=1000, traps=[InvalidOperation, DivisionByZero, Overflow, Inexact])

# Informational ratios (a fee as a percentage of the subtotal) may repeat.
_RATIO = Context(prec=50, rounding=ROUND_HALF_UP)


def normalize_currency_code(code: object) -> str | None:
    """Return the upper-case code, or None if it is not 3 or 4 ASCII letters.

    Only ASCII letters are accepted, so a look-alike letter from another
    script cannot be upper-cased into a known code ("ı".upper() is "I").
    """
    if not isinstance(code, str) or not 3 <= len(code) <= 4:
        return None
    if not (code.isascii() and code.isalpha()):
        return None
    return code.upper()


def exact_sum(*terms: Decimal) -> Decimal:
    """Add amounts exactly, whatever the caller's decimal context."""
    total = Decimal(0)
    for term in terms:
        total = _EXACT.add(total, term)
    return total


def exact_sub(left: Decimal, right: Decimal) -> Decimal:
    """Subtract exactly, whatever the caller's decimal context."""
    return _EXACT.subtract(left, right)


def exact_mul(*factors: Decimal) -> Decimal:
    """Multiply exactly, whatever the caller's decimal context."""
    product = Decimal(1)
    for factor in factors:
        product = _EXACT.multiply(product, factor)
    return product


def percent_of(amount: Decimal, percentage: Decimal) -> Decimal:
    """amount × percentage / 100, exactly."""
    return _EXACT.divide(_EXACT.multiply(amount, percentage), Decimal(100))


def ratio_percent(part: Decimal, whole: Decimal) -> Decimal:
    """part / whole × 100 to two places, for reports only (never a verdict)."""
    if whole <= 0:
        return Decimal(0)
    return _RATIO.multiply(_RATIO.divide(part, whole), Decimal(100)).quantize(
        Decimal("0.01"), context=_RATIO
    )


def precision_error(label: str, amount: Decimal, units: int) -> str | None:
    """An error message if a claimed amount does not fit the minor units."""
    if fits_minor_units(amount, units):
        return None
    return f"{label} {amount} has more decimal places than the currency allows ({units})"


def custom_minor_units(custom: Mapping[str, int] | Iterable[str] | None) -> dict[str, int]:
    """Turn a guard's custom currencies into a code -> minor units table.

    A mapping gives each code its minor units. A plain set or list of codes
    gets 2 minor units each, as before.
    """
    if not custom:
        return {}
    if isinstance(custom, str):
        raise TypeError("custom currencies must be a set of codes or a mapping, not a string")
    items = custom.items() if isinstance(custom, Mapping) else ((c, DEFAULT_MINOR_UNITS) for c in custom)
    table = {}
    explicit = isinstance(custom, Mapping)
    for code, units in items:
        normalized = normalize_currency_code(code)
        if normalized is None:
            raise ValueError(f"custom currency code must be 3 or 4 ASCII letters, got {code!r}")
        if type(units) is not int or not 0 <= units <= 18:
            raise ValueError(f"minor units for {normalized} must be an int from 0 to 18, got {units!r}")
        if normalized in MINOR_UNITS:
            # A known code keeps its own minor units: naming it again adds
            # nothing, and giving it other units is a mistake.
            if explicit and units != MINOR_UNITS[normalized]:
                raise ValueError(
                    f"{normalized} has {MINOR_UNITS[normalized]} minor units; "
                    f"custom currencies cannot change that (got {units})"
                )
            continue
        table[normalized] = units
    return table


def minor_units_for(code: object, extra: Mapping[str, int] | None = None) -> int | None:
    """Return the minor units of a currency code, or None if it is unknown."""
    normalized = normalize_currency_code(code)
    if normalized is None:
        return None
    if normalized in MINOR_UNITS:
        return MINOR_UNITS[normalized]
    if extra:
        return extra.get(normalized)
    return None


def to_amount(value: object) -> Decimal | None:
    """Parse an amount from an int, float, str or Decimal.

    Returns None for anything else, for a bool, for NaN or infinity, and for
    a string that is not plain ASCII decimal notation (no spaces, no "_", no
    digits from other scripts). A float goes through str(), so 0.1 is read
    as Decimal("0.1").
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, str) and not (value and set(value) <= _AMOUNT_CHARS):
        return None
    elif isinstance(value, (int, float, str)):
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not amount.is_finite():
        return None
    return amount


def decimal_places(amount: Decimal) -> int:
    """Return how many decimal places an amount needs (trailing zeros ignored).

    Only for finite amounts: fits_minor_units refuses NaN and infinity first.
    """
    _, digits, exponent = amount.as_tuple()
    trailing_zeros = 0
    for digit in reversed(digits):
        if digit:
            break
        trailing_zeros += 1
    if trailing_zeros == len(digits):
        return 0
    return max(0, -(exponent + trailing_zeros))


def fits_minor_units(amount: Decimal, units: int) -> bool:
    """True if the amount is finite and has no more decimal places than allowed."""
    return amount.is_finite() and decimal_places(amount) <= units


def round_money(amount: Decimal, units: int) -> Decimal:
    """Round half up (away from zero on a tie) to the given minor units."""
    return amount.quantize(Decimal(1).scaleb(-units), context=_CONTEXT)



def resolve_minor_units(currency: object) -> int:
    """Minor units for a guard built for one currency.

    None means 2 decimal places. An unknown code raises ValueError, so a guard
    is never built that would round to the wrong precision.
    """
    if currency is None:
        return DEFAULT_MINOR_UNITS
    units = minor_units_for(currency)
    if units is None:
        raise ValueError(f"Unknown currency code: {currency!r}")
    return units
