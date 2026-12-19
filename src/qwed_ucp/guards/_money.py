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

import math
from collections.abc import Iterable, Mapping
from decimal import (
    ROUND_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
    Context,
    Decimal,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
)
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


def exact_scaled(value: int, scale: int) -> Decimal:
    """value × 10^-scale, exactly, whatever the caller's decimal context."""
    return _EXACT.scaleb(Decimal(value), -scale)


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


# The longest amount text, and the largest exponent either way it may be
# written with: the Express middleware's MAX_AMOUNT_TEXT and MAX_EXPONENT.
_MAX_AMOUNT_TEXT = 64
_MAX_EXPONENT = 64


def _exponent_within_bounds(text: str) -> bool:
    """Whether the exponent written after "e" in amount text is within ±64.

    This is the exponent as Express reads it, not the one Decimal keeps
    after moving the decimal point. ``text`` is already known to be a
    finite decimal number.
    """
    _, _, exponent = text.lower().partition("e")
    return not exponent or abs(int(exponent)) <= _MAX_EXPONENT


def _int_within_bounds(value: int) -> bool:
    """Whether Express reads an integer: it holds a JSON integer as a float,
    written with an exponent once it is large (1e+65 for 10**65)."""
    try:
        return _exponent_within_bounds(repr(float(value)))
    except OverflowError:
        return False


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def to_amount(value: object) -> Decimal | None:
    """Parse an amount from an int, float, str or Decimal.

    Returns None for anything else, for a bool, for NaN or infinity, and for
    a string that is not plain ASCII decimal notation (no spaces, no "_", no
    digits from other scripts). A float goes through str(), so 0.1 is read
    as Decimal("0.1"). Text longer than 64 characters, or a string, float or
    int written with an exponent beyond ±64, is refused, as the Express
    middleware refuses it; the length is checked before the text is parsed.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        if not _int_within_bounds(value):
            return None
        amount = Decimal(value)
    elif isinstance(value, str):
        if not (value and len(value) <= _MAX_AMOUNT_TEXT and set(value) <= _AMOUNT_CHARS):
            return None
        amount = _decimal(value)
    elif isinstance(value, float):
        amount = _decimal(str(value))
    else:
        return None
    if amount is None or not amount.is_finite():
        return None
    if isinstance(value, (str, float)) and not _exponent_within_bounds(str(value)):
        return None
    return amount


# The most digits, and the largest exponent either way, a Decimal rate may have.
_RATE_BOUND = 64


def parse_rate(value: object) -> Decimal | None:
    """A rate as a fraction from 0 to 1 (0.0825 is 8.25%), or None.

    A rate given as text or a float is read within the bounds of
    ``to_amount``, as the Express middleware reads it. A Decimal, which only
    a Python caller can pass, may not have more than 64 digits or an
    exponent beyond ±64; a longer one is refused rather than worked through.
    """
    rate = to_amount(value)
    if rate is None or rate < 0 or rate > 1:
        return None
    _, digits, exponent = rate.as_tuple()
    if isinstance(value, Decimal) and (len(digits) > _RATE_BOUND or not -_RATE_BOUND <= exponent <= _RATE_BOUND):
        return None
    return rate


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


ROUNDING = MappingProxyType({
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "down": ROUND_DOWN,
    "up": ROUND_UP,
})

# The largest integer UCP allows on the wire, 2^53 - 1 (Overview,
# "Integer range and ingestion"): every JSON implementation reads integers up
# to it exactly.
MAX_SAFE_INTEGER = 2**53 - 1


def round_money(amount: Decimal, units: int, mode: str = "half_up") -> Decimal:
    """Round to the given minor units: half up (away from zero on a tie) by
    default, or by one of the other ``ROUNDING`` modes."""
    return amount.quantize(Decimal(1).scaleb(-units), rounding=ROUNDING[mode], context=_CONTEXT)


def to_minor(value: object) -> int | None:
    """Read a UCP amount: an integer within ±(2^53 - 1), or None.

    A JSON integer, or a float with an integral value (100.0 is 100; -0.0 is
    0), since JavaScript reads both alike. A bool, a string, a fraction, NaN,
    infinity and anything out of range are refused.
    """
    if type(value) is int:
        number = value
    elif type(value) is float and math.isfinite(value) and value.is_integer():
        number = int(value)
    else:
        return None
    return number if -MAX_SAFE_INTEGER <= number <= MAX_SAFE_INTEGER else None



def show(value: object, limit: int = 60) -> str:
    """A caller's value in a message, cut short.

    repr() refuses an int of more than 4300 digits (and a container holding
    one) with ValueError; such a value is named, not shown, so a guard
    reports it instead of raising.
    """
    try:
        text = repr(value)
    except ValueError:
        text = f"<{type(value).__name__} too large to show>"
    return text if len(text) <= limit else text[:limit - 3] + "..."


def as_float(value: object) -> float | str:
    """float(value) for a result's details, or its text when no float holds it."""
    try:
        result = float(value)
    except (OverflowError, ValueError, TypeError):
        return show_text(value)
    return result if math.isfinite(result) else show_text(value)


def show_text(value: object) -> str:
    """str(value) for a message, or a name for an int too large to write."""
    try:
        return str(value)
    except ValueError:
        return f"<{type(value).__name__} too large to show>"


def minor_decimal(value: object) -> int | None:
    """A minor-unit amount passed to a guard helper as an int or a Decimal:
    an integer within ?(2^53 - 1), or None (a bool, a fraction, NaN,
    infinity, anything out of range)."""
    if type(value) is int:
        number = value
    elif not isinstance(value, Decimal) or not value.is_finite():
        return None
    elif value.is_zero():
        # Any exponent: 0E+21 is zero, though its adjusted exponent is 21.
        number = 0
    elif value.adjusted() <= 20 and value == value.to_integral_value():
        # The exponent bound keeps 1E+999999 from being expanded.
        number = int(value)
    else:
        return None
    return number if -MAX_SAFE_INTEGER <= number <= MAX_SAFE_INTEGER else None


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
