"""The Python half of the soundness eval: the one part that runs the code
under check.

    PYTHONPATH=<release>/src python evals/python_runner.py < cases.json > python-results.json

Reads the cases (``python -m evals.run --runner-cases``: [{id, check,
input}]) on stdin, runs each through the installed or PYTHONPATH qwed_ucp,
and writes what came back:

    {"qwed_ucp_version": ..., "python": ..., "results": [{id, status, accepted, error}]}

It decides nothing: no outcome, no report, no commit. evals/run.py builds the
report from these results, in a process (eval.yml's attest job) that never
imports qwed_ucp, so the code under check cannot write its own report.

- ``checkout``: ``UCPVerifier(**options).verify_checkout(checkout)``; accepted
  when its Verification Context document's admission is ADMIT.
- ``attestation``: a token ``AttestationGuard`` issues for ``signed``,
  checked by ``verify_attestation`` against ``presented`` (default: the
  signed checkout); accepted when the token verifies.

A verifier that raises gives status ERROR with the exception; one that ends
in ENGINE_ERROR is reported with that status. Both are errors to the eval.
"""

from __future__ import annotations

import json
import platform
import secrets
import sys
from typing import Any


def _checkout(given: dict[str, Any]) -> tuple[str, bool]:
    from qwed_ucp import UCPVerifier

    result = UCPVerifier(**given.get("options", {})).verify_checkout(given["checkout"])
    document = result.to_verification_context()
    return result.status.name, document["context"]["decision"]["admission"] == "ADMIT"


def _attestation(given: dict[str, Any]) -> tuple[str, bool]:
    from qwed_ucp import AttestationGuard, TrustStatus, UCPVerifier

    options = given.get("options", {})
    # The verifier the guard signs with: an engine error there is no verdict.
    if UCPVerifier(**options).verify_checkout(given["signed"]).status is TrustStatus.ENGINE_ERROR:
        return "ENGINE_ERROR", False
    # A key made for this run only: no key material is stored.
    guard = AttestationGuard(secret_key=secrets.token_hex(32), **options)
    signed = guard.sign_checkout(given["signed"], None, transaction_attempt_id="eval", request_nonce="eval")
    if not signed.token:
        return "NOT_SIGNED", False
    checked = guard.verify_attestation(
        signed.token, expected_transaction_attempt_id="eval", expected_request_nonce="eval",
        expected_checkout=given.get("presented", given["signed"]), consume=False)
    return ("ACCEPTED", True) if checked.verified is True else ("REFUSED", False)


CHECKS = {"checkout": _checkout, "attestation": _attestation}


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    try:
        status, accepted = CHECKS[case["check"]](case["input"])
        return {"id": case["id"], "status": status, "accepted": accepted is True, "error": None}
    except Exception as exc:  # a verifier that raises has accepted nothing
        return {"id": case["id"], "status": "ERROR", "accepted": False, "error": f"{type(exc).__name__}: {exc}"}


def run_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    from importlib import metadata

    try:
        version = metadata.version("qwed-ucp")
    except metadata.PackageNotFoundError:
        import qwed_ucp

        version = getattr(qwed_ucp, "__version__", None)
    return {"qwed_ucp_version": version, "python": platform.python_version(),
            "results": [run_case(c) for c in cases if c["check"] in CHECKS]}


def main() -> int:
    cases = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    sys.stdout.write(json.dumps(run_cases(cases)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
