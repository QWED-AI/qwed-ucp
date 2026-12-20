"""The canonical JSON encoding of the QWED Verification Context.

qwed-verification spec v1.0 section 3.3 (RFC 8785, JSON Canonicalization
Scheme): UTF-8 with non-ASCII characters as they are, object keys sorted by
UTF-16 code units, no whitespace, and every number written as ECMAScript's
``Number.prototype.toString`` writes the nearest IEEE-754 double. A
``proof_ref`` and a checkout's hash are SHA-256 of this encoding.

The encoder takes exact JSON types only (dict, list, str, int, float, bool,
None; no subclasses, which can show the encoder one content and hold
another) and refuses, with ``CanonicalJsonError``, what the encoding cannot
hold: NaN or an infinity, an integer no double holds exactly, a lone UTF-16
surrogate, a non-string key, or any other type.

The shared vectors of qwed-verification (``sdk-fixtures/encoding`` and
``sdk-fixtures/documents``, copied to ``tests/fixtures/qwed_verification``)
are its test, as they are for the QWED SDKs.
"""

import hashlib
import json
import math
from typing import Any

SHA256_PREFIX = "sha256:"
_INEXACT_INTEGER = "an integer no IEEE-754 double holds exactly"
_MAX_DEPTH = 64


class CanonicalJsonError(ValueError):
    """A value the canonical encoding cannot hold."""


def _string(value: str) -> str:
    for ch in value:
        if "\ud800" <= ch <= "\udfff":
            raise CanonicalJsonError("a string holds a lone UTF-16 surrogate")
    # json.dumps escapes exactly what RFC 8785 escapes once ensure_ascii is
    # off: '"', '\\' and characters below U+0020 (as \b \t \n \f \r or
    # \u00xx, lowercase).
    return json.dumps(value, ensure_ascii=False)


def _number(value: float) -> str:
    if not math.isfinite(value):
        raise CanonicalJsonError("NaN and infinities have no canonical encoding")
    if value == 0:
        return "0"  # -0.0 too
    sign = "-" if value < 0 else ""
    # repr gives the shortest digits that read back as this double, as
    # ECMAScript does; only where it switches to an exponent differs.
    mantissa, _, exponent = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    # value = coefficient x 10^e10, then as 0.digits x 10^point
    coefficient = int(whole + fraction)
    e10 = (int(exponent) if exponent else 0) - len(fraction)
    while coefficient % 10 == 0:
        coefficient //= 10
        e10 += 1
    digits = str(coefficient)
    k = len(digits)
    point = e10 + k
    if k <= point <= 21:
        return sign + digits + "0" * (point - k)
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * (-point) + digits
    exp = point - 1
    exp_text = ("+" if exp >= 0 else "-") + str(abs(exp))
    if k == 1:
        return sign + digits + "e" + exp_text
    return sign + digits[0] + "." + digits[1:] + "e" + exp_text


def _integer(value: int) -> str:
    try:
        as_double = float(value)
    except OverflowError:
        raise CanonicalJsonError(_INEXACT_INTEGER) from None
    if int(as_double) != value:
        raise CanonicalJsonError(_INEXACT_INTEGER)
    return _number(as_double)


def _encode(value: Any, depth: int) -> str:
    kind = type(value)
    if value is None:
        return "null"
    if kind is bool:
        return "true" if value else "false"
    if kind is int:
        return _integer(value)
    if kind is float:
        return _number(value)
    if kind is str:
        return _string(value)
    if depth >= _MAX_DEPTH:
        raise CanonicalJsonError("a value nested too deeply")
    if kind is list:
        return "[" + ",".join(_encode(item, depth + 1) for item in list.__iter__(value)) + "]"
    if kind is dict:
        items = list(dict.items(value))
        for key, _ in items:
            if type(key) is not str:
                raise CanonicalJsonError("an object key that is not a string")
            _string(key)
        items.sort(key=lambda item: item[0].encode("utf-16-be"))
        return "{" + ",".join(_string(k) + ":" + _encode(v, depth + 1) for k, v in items) + "}"
    raise CanonicalJsonError(f"{kind.__name__} is not a JSON value")


def canonical_json(value: Any) -> str:
    """``value`` in the canonical encoding, or ``CanonicalJsonError``."""
    return _encode(value, 0)


def sha256_ref(value: Any) -> str:
    """``"sha256:"`` and the hex SHA-256 of ``value``'s canonical encoding."""
    return SHA256_PREFIX + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


# Beyond +-2**53 a whole number has several readings: the integer
# 1000000000000000128 and the double that holds it exactly encode alike, but
# the guards read the integer's digits and the double's shortest form
# (1.0000000000000001E+18). A checkout's hash binds what the guards read, so
# it refuses those numbers, as the spec's evidence schema bounds integers.
_LARGEST_EXACT_INTEGER = 2**53


def _check_checkout_numbers(value: Any, depth: int = 0) -> None:
    kind = type(value)
    if kind is int or kind is float:
        if abs(value) > _LARGEST_EXACT_INTEGER:
            raise CanonicalJsonError("a number beyond +-2**53, which the guards may read otherwise")
    elif kind is dict or kind is list:
        # Refuse at the encoder's depth limit rather than stop there: a value
        # that holds itself twice (a = []; a += [a, a]) would otherwise be
        # walked down every branch, 2**64 paths.
        if depth >= _MAX_DEPTH:
            raise CanonicalJsonError("a value nested too deeply")
        items = dict.values(value) if kind is dict else list.__iter__(value)
        for item in items:
            _check_checkout_numbers(item, depth + 1)


def checkout_ref(checkout: Any) -> str:
    """A checkout's hash: ``sha256_ref`` of it, refusing any number beyond
    +-2**53 (``CanonicalJsonError``), where one JSON value can be read as two
    amounts."""
    _check_checkout_numbers(checkout)
    return sha256_ref(checkout)


def _unique_keys(pairs: list) -> dict:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise CanonicalJsonError("an object names a key twice")
    return value


def _exact_integer(digits: str) -> int:
    try:
        value = int(digits)
    except ValueError:  # more digits than int_max_str_digits
        raise CanonicalJsonError(_INEXACT_INTEGER) from None
    _integer(value)
    return value


def _finite(digits: str) -> float:
    value = float(digits)
    if not math.isfinite(value):
        raise CanonicalJsonError("a number beyond the largest double")
    return value


def _no_constant(name: str) -> Any:
    raise CanonicalJsonError(f"{name} is not JSON")


def read_json_text(text: str) -> Any:
    """The JSON value ``text`` holds, read as the canonical encoding reads it.

    Refuses (``CanonicalJsonError``) a key named twice in an object, NaN and
    infinities, and an integer literal no double holds exactly; ``json``'s
    own errors for text that is not JSON are ``ValueError`` too.
    """
    return json.loads(
        text,
        object_pairs_hook=_unique_keys,
        parse_int=_exact_integer,
        parse_float=_finite,
        parse_constant=_no_constant,
    )
