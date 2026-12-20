"""A QWED Verification Context document for a checkout's verification (#80).

qwed-verification's spec v1.0 (``spec/v1.0/verification-context.md`` in
QWED-AI/qwed-verification) defines one document per verification: the
formal statement checked, how it is interpreted, which verifier discharged
it, the evidence, a commitment to all of these (``proof_ref``), the verdict
and the admission. ``verification_context(result)`` builds that document
from a ``UCPVerificationResult``; the Express middleware's
``toVerificationContext`` builds the same document from its result.

The document is v1.0: it is not signed. Its ``proof_ref`` shows that the
document is whole, not who wrote it; anyone can build one. A consumer that
must know the document came from this verifier verifies the checkout itself
or relies on a signed attestation.

Verdicts. The spec has no FAILED: a claim the verifier disproves is
``VERIFIED`` with admission ``DENY``. So:

=========================================  ================  =========
qwed-ucp status                            verdict           admission
=========================================  ================  =========
VERIFIED                                   ``VERIFIED``      ``ADMIT``
FAILED                                     ``VERIFIED``      ``DENY``
UNVERIFIABLE, UNSUPPORTED, PARTIAL         ``UNVERIFIABLE``  ``DENY``
ENGINE_ERROR, QUARANTINED                  ``BLOCKED``       ``DENY``
=========================================  ================  =========

Gate on ``context.decision.admission == "ADMIT"``, never on the verdict: a
``VERIFIED`` document is also what a checkout proven wrong gets.

The document is built from these fields of the result: its status and
verified flag, its guards' names, statuses and verified flags, its reading
context and the checkout's hash. They are checked for form and consistency
only: a status or guard list this release does not produce, a context it
does not read, another qwed-ucp version, a missing or malformed hash, or a
status that disagrees with the guards gives a ``BLOCKED`` document. A
change that stays consistent (another supported context, another
well-formed hash) or a result built by hand is not detected: build the
document from the result ``verify_checkout`` returned, unchanged. No error
text and no value of the checkout is copied in.
"""

from typing import Any

from qwed_ucp.canonical import sha256_ref
from qwed_ucp.context import ReadingContext, rebuild_context
from qwed_ucp.types import TrustStatus, aggregate_status

SPEC_VERSION = "1.0"
VERIFIER = "qwed-ucp"
# The guards UCPVerifier.verify_checkout runs, in order. The Express
# middleware's verifyCheckoutLocally runs the same guards, in the same order,
# with the same verdicts, so the two implementations write the same document.
GUARDS = ("Money Guard", "State Guard", "Structure Guard", "Line Items Guard")
OUTCOME_TREATMENT = (
    "FAILED is VERIFIED with admission DENY; UNVERIFIABLE, UNSUPPORTED and PARTIAL "
    "are UNVERIFIABLE; ENGINE_ERROR and QUARANTINED are BLOCKED; only VERIFIED is ADMIT"
)

_VERDICTS = {
    TrustStatus.VERIFIED: "VERIFIED",
    TrustStatus.FAILED: "VERIFIED",
    TrustStatus.UNVERIFIABLE: "UNVERIFIABLE",
    TrustStatus.UNSUPPORTED: "UNVERIFIABLE",
    TrustStatus.PARTIAL: "UNVERIFIABLE",
    TrustStatus.ENGINE_ERROR: "BLOCKED",
    TrustStatus.QUARANTINED: "BLOCKED",
}


def formal_statement(context: ReadingContext | None) -> str:
    """What a verification in ``context`` checks, in words."""
    if context is None:
        return "The checkout's amounts, line items and state follow UCP as qwed-ucp reads them."
    if context.minor:
        reading = f"follow UCP {context.spec_version}, amounts in signed integer minor units"
    else:
        reading = ("follow qwed-ucp's decimal format (positive decimal major units, "
                   "as before 0.7.0; no UCP version)")
    return (f"The checkout's amounts, line items and state {reading}; "
            f"computed amounts are rounded {context.rounding_mode}.")


def interpretation(context: ReadingContext | None) -> dict[str, str]:
    if context is None:
        return {"dialect": "unknown reading context"}
    if context.minor:
        return {"dialect": f"UCP {context.spec_version}, signed integer minor units"}
    return {"dialect": "qwed-ucp decimal, positive major units"}


def _reading_context(recorded: Any) -> ReadingContext | None:
    """The context a result records, if it is exactly what this release records."""
    from qwed_ucp import __version__

    if type(recorded) is not dict:
        return None
    try:
        context = rebuild_context(
            amount_format=recorded.get("amount_format"),
            # In the decimal format the record has no spec version.
            **({"spec_version": recorded.get("spec_version")}
               if recorded.get("amount_format") == "minor" else {}),
            rounding_mode=recorded.get("rounding_mode"),
        )
    except (TypeError, ValueError):
        return None
    if recorded.get("qwed_ucp_version") != __version__ or recorded != context.as_dict():
        return None
    return context


def _guard_statuses(guards: Any) -> list[dict[str, str]] | None:
    """The guards' names and statuses, if they are this verifier's guards."""
    if type(guards) is not list or len(guards) != len(GUARDS):
        return None
    statuses = []
    for guard, name in zip(guards, GUARDS, strict=True):
        status = getattr(guard, "status", None)
        if getattr(guard, "guard_name", None) != name or status not in _VERDICTS:
            return None
        verified = getattr(guard, "verified", None)
        if type(verified) is not bool or (status is TrustStatus.VERIFIED) is not verified:
            return None
        statuses.append({"guard": name, "status": status.name})
    return statuses


def _is_hash(value: Any) -> bool:
    return (type(value) is str and len(value) == 71 and value.startswith("sha256:")
            and all(c in "0123456789abcdef" for c in value[7:]))


def build_document(
    *,
    context: ReadingContext | None,
    status: str | None,
    guards: list[dict[str, str]] | None,
    checkout_hash: str | None,
    verdict: str,
    admission: str,
    verifier_version: str,
    guard_names: tuple[str, ...],
) -> dict[str, Any]:
    """The document, with its proof_ref when the verdict is VERIFIED."""
    configuration: dict[str, Any] = {"guards": list(guard_names)}
    if context is not None:
        recorded = context.as_dict()
        configuration.update(
            amount_format=recorded["amount_format"],
            spec_version=recorded["spec_version"],
            rounding_mode=recorded["rounding_mode"],
        )
    evidence: dict[str, Any] = {"checkout_hash": checkout_hash, "status": status, "guards": guards}
    statement = formal_statement(context)
    vc_context = {
        "interpretation": interpretation(context),
        "proof": {
            "verifier": VERIFIER,
            "verifier_version": verifier_version,
            "configuration": configuration,
            "outcome_treatment": OUTCOME_TREATMENT,
        },
        "evidence": {"evidence": evidence},
        "decision": {"admission": admission},
    }
    proof_ref = sha256_ref({"formal_statement": statement, "context": vc_context}) if verdict == "VERIFIED" else None
    vc_context["evidence"]["proof_ref"] = proof_ref
    return {
        "spec_version": SPEC_VERSION,
        "object": {"formal_statement": statement},
        "context": vc_context,
        "verdict": verdict,
    }


def _blocked(context: ReadingContext | None = None, status: str | None = None) -> dict[str, Any]:
    from qwed_ucp import __version__

    return build_document(
        context=context, status=status, guards=None, checkout_hash=None,
        verdict="BLOCKED", admission="DENY", verifier_version=__version__,
        guard_names=GUARDS,
    )


def verification_context(result: Any) -> dict[str, Any]:
    """The Verification Context v1.0 document for ``result``, a
    ``UCPVerificationResult`` from ``UCPVerifier.verify_checkout``.

    Never raises: what cannot be stated gives a ``BLOCKED`` document.
    """
    from qwed_ucp import __version__

    try:
        context = _reading_context(getattr(result, "context", None))
        status = getattr(result, "status", None)
        if context is None or status not in _VERDICTS:
            return _blocked(context)
        guards = _guard_statuses(getattr(result, "guards", None))
        checkout_hash = getattr(result, "checkout_hash", None)
        if guards is None or not _is_hash(checkout_hash):
            return _blocked(context, status.name)
        # The status is the guards' most severe, and verified says the same.
        if status is not aggregate_status([TrustStatus[g["status"]] for g in guards]) or (
                getattr(result, "verified", None) is True) is not (status is TrustStatus.VERIFIED):
            return _blocked(context, status.name)
        verdict = _VERDICTS[status]
        return build_document(
            context=context, status=status.name, guards=guards, checkout_hash=checkout_hash,
            verdict=verdict, admission="ADMIT" if status is TrustStatus.VERIFIED else "DENY",
            verifier_version=__version__, guard_names=GUARDS,
        )
    except Exception:
        return _blocked()
