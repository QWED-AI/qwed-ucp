import functools
import sys
from enum import Enum, auto
from typing import Any


class TrustStatus(Enum):
    """Typed trust verdict for verification results.
    
    Replaces ambiguous ``verified: bool`` with explicit trust states.
    ``verified`` remains as a derived convenience property.
    """
    VERIFIED = auto()
    FAILED = auto()
    UNVERIFIABLE = auto()
    UNSUPPORTED = auto()
    PARTIAL = auto()
    ENGINE_ERROR = auto()
    QUARANTINED = auto()


# Ordering for aggregation: lower index = more severe
_TRUST_SEVERITY = [
    TrustStatus.ENGINE_ERROR,
    TrustStatus.QUARANTINED,
    TrustStatus.FAILED,
    TrustStatus.UNVERIFIABLE,
    TrustStatus.UNSUPPORTED,
    TrustStatus.PARTIAL,
    TrustStatus.VERIFIED,
]

_TRUST_SEVERITY_INDEX = {s: i for i, s in enumerate(_TRUST_SEVERITY)}


def aggregate_status(statuses: list[TrustStatus]) -> TrustStatus:
    """Return the most-severe trust status from a list (fail-closed)."""
    if any(s not in _TRUST_SEVERITY_INDEX for s in statuses):
        return TrustStatus.ENGINE_ERROR
    return min(statuses, key=lambda s: _TRUST_SEVERITY_INDEX[s], default=TrustStatus.FAILED)


_TOO_LARGE_NOTE = "<int too large to show>"
_TOO_DEEP_NOTE = "<value nested too deeply to show>"
# Containers nested deeper than this are replaced by a note: writable() is
# recursive, and a caller's value (JSON nested hundreds deep) must not raise
# RecursionError while a result is built.
_MAX_DEPTH = 64


@functools.lru_cache(maxsize=4)
def _power_of_ten(digits: int) -> int:
    return 10**digits


def _too_large_to_write(value: Any) -> bool:
    """True for an int that str() and repr() refuse.

    They refuse one with more digits than Python's int_max_str_digits (4300
    by default; PYTHONINTMAXSTRDIGITS or sys.set_int_max_str_digits() change
    it, 0 lifts it). Python before 3.10.7 has no limit.
    """
    if type(value) is not int:
        return False
    limit = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else 0
    return limit > 0 and abs(value) >= _power_of_ten(limit)


def writable(value: Any, _depth: int = 0) -> Any:
    """``value`` with every int too large to write replaced by a note.

    Results keep the caller's values in their ``details``; this keeps them
    printable and JSON-encodable whatever the caller sent. Dict keys are
    replaced too, and containers nested more than 64 deep.
    """
    if isinstance(value, (dict, list, tuple)) and _depth >= _MAX_DEPTH:
        return _TOO_DEEP_NOTE
    if isinstance(value, dict):
        return {(_TOO_LARGE_NOTE if _too_large_to_write(key) else key): writable(item, _depth + 1)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [writable(item, _depth + 1) for item in value]
    if _too_large_to_write(value):
        return _TOO_LARGE_NOTE
    return value


def reconcile_trust_status(
    verified: bool, status: TrustStatus | None
) -> tuple[bool, TrustStatus]:
    """Reconcile verified/status pair: explicit status takes precedence.
    
    Used in ``__post_init__`` of every result dataclass to keep logic
    in one place instead of duplicating across ~12 classes.
    """
    if status is not None:
        return (status == TrustStatus.VERIFIED, status)
    return (verified, TrustStatus.VERIFIED if verified else TrustStatus.FAILED)
