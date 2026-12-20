"""The reading context: how a checkout's amounts are read.

The same JSON can mean different amounts: ``"amount": 100`` is 100 dollars in
the decimal format qwed-ucp used before 0.7.0, and 1 dollar in the minor
units the UCP specification defines. Every result records the context it was
read in, and an attestation is accepted only in the context it was issued in.

The context comes from the integrator's configuration, never from the
checkout: an option with a value not listed here raises ``ValueError``.

This is not the QWED Verification Context (the qwed-verification
specification's document with interpretation, proof, evidence and decision);
it covers only how amounts are read.
"""

import os
import sys
import warnings
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

# ``minor``: signed integer minor units, as UCP defines them (the default).
# ``decimal``: decimal major units with every amount positive, the format
# qwed-ucp read before 0.7.0. It follows no UCP version, is deprecated since
# 0.8.0 and is to be removed in 1.0.0.
AMOUNT_FORMATS = ("minor", "decimal")

DECIMAL_DEPRECATION = (
    "amount_format='decimal' is deprecated since qwed-ucp 0.8.0 and is to be removed in 1.0.0: "
    "send amounts in minor units, as UCP defines them (amount_format='minor', the default)"
)
_PACKAGE = os.path.dirname(os.path.abspath(__file__))
# Set while qwed_ucp rebuilds a context it already holds (from a result's
# record), so that only the integrator's own request for the decimal format
# warns. A ContextVar, so one thread or task never silences another.
_REBUILDING: ContextVar[bool] = ContextVar("qwed_ucp_rebuilding_context", default=False)


def _caller_stacklevel() -> int:
    """The stacklevel of the first frame outside qwed_ucp (and outside
    ReadingContext's dataclass-generated __init__), so the warning names the
    integrator's line, not ours."""
    frame, level = sys._getframe(2), 2  # skip this function and __post_init__
    while frame is not None:
        code = frame.f_code
        ours = code is ReadingContext.__init__.__code__ or (
            not code.co_filename.startswith("<")
            and os.path.abspath(code.co_filename).startswith(_PACKAGE + os.sep))
        if not ours:
            return level
        frame, level = frame.f_back, level + 1
    return level

# UCP versions whose checkout amounts this release reads. 2026-01-11 and
# 2026-01-23 wrote discounts as positive amounts and are not supported.
SPEC_VERSIONS = ("2026-04-08", "2026-08-25")
DEFAULT_SPEC_VERSION = "2026-08-25"

# How a computed amount (a rate times a base, a line's price times its
# quantity) is rounded to a whole minor unit. ``down`` rounds toward zero and
# ``up`` away from zero. UCP leaves rounding to the business; this is the
# integrator's statement of how its business rounds.
ROUNDING_MODES = ("half_up", "half_even", "down", "up")


def _choice(name: str, value: object, allowed: tuple[str, ...]) -> str:
    if type(value) is not str or value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}, got {value!r}")
    return value


@dataclass(frozen=True)
class ReadingContext:
    """The options that change how a checkout's amounts are read."""

    amount_format: str = "minor"
    spec_version: str = DEFAULT_SPEC_VERSION
    rounding_mode: str = "half_up"

    def __post_init__(self):
        _choice("amount_format", self.amount_format, AMOUNT_FORMATS)
        _choice("spec_version", self.spec_version, SPEC_VERSIONS)
        _choice("rounding_mode", self.rounding_mode, ROUNDING_MODES)
        if self.amount_format == "decimal" and not _REBUILDING.get():
            # Every verifier, guard and middleware builds its context here,
            # so every way of asking for the decimal format warns. The
            # verdicts do not change.
            warnings.warn(DECIMAL_DEPRECATION, DeprecationWarning, stacklevel=_caller_stacklevel())

    @property
    def minor(self) -> bool:
        return self.amount_format == "minor"

    def as_dict(self) -> dict[str, Any]:
        """The context as recorded in results and attestations.

        In the decimal format the spec version is None: those amounts follow
        no UCP version.
        """
        from qwed_ucp import __version__

        return {
            "amount_format": self.amount_format,
            "spec_version": self.spec_version if self.minor else None,
            "rounding_mode": self.rounding_mode,
            "qwed_ucp_version": __version__,
        }


def rebuild_context(**options: Any) -> "ReadingContext":
    """A ReadingContext qwed_ucp rebuilds from what it recorded: validated as
    any other, without the decimal deprecation warning, which the
    integrator's own request for that format has already given."""
    token = _REBUILDING.set(True)
    try:
        return ReadingContext(**options)
    finally:
        _REBUILDING.reset(token)


def make_context(
    context: "ReadingContext | None" = None,
    *,
    amount_format: str | None = None,
    spec_version: str | None = None,
    rounding_mode: str | None = None,
) -> ReadingContext:
    """A context from an existing one or from the three options (not both)."""
    options = {
        key: value
        for key, value in (
            ("amount_format", amount_format),
            ("spec_version", spec_version),
            ("rounding_mode", rounding_mode),
        )
        if value is not None
    }
    if context is not None:
        if not isinstance(context, ReadingContext):
            raise TypeError("context must be a ReadingContext")
        if options:
            raise ValueError("pass either context or amount_format/spec_version/rounding_mode, not both")
        return context
    return ReadingContext(**options)


def context_matches(recorded: object, context: ReadingContext) -> bool:
    """True if a recorded context (from a token) reads amounts as this one does.

    The amount format, spec version and rounding mode must be equal; the
    qwed-ucp version must be recorded but may differ, so an upgrade does not
    refuse tokens it reads the same way.
    """
    if not isinstance(recorded, Mapping):
        return False
    expected = context.as_dict()
    return (
        type(recorded.get("qwed_ucp_version")) is str
        and all(recorded.get(key, object()) == expected[key]
                for key in ("amount_format", "spec_version", "rounding_mode"))
    )
