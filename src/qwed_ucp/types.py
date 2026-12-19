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


# str() and repr() refuse an int of more than 4300 digits (Python's
# int_max_str_digits), so a result holding one could not be printed, logged
# or sent as JSON.
_TOO_LARGE_TO_WRITE = 10**4300


def writable(value: Any) -> Any:
    """``value`` with every int too large to write replaced by a note.

    Results keep the caller's values in their ``details``; this keeps them
    printable and JSON-encodable whatever the caller sent.
    """
    if isinstance(value, dict):
        return {key: writable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [writable(item) for item in value]
    if type(value) is int and abs(value) >= _TOO_LARGE_TO_WRITE:
        return "<int too large to show>"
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
