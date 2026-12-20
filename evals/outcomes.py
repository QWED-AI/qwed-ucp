"""What a case's results mean: shared by evals/run.py, which writes a report,
and evals/release_check.py, which checks one.

Both derive a case's outcome from its known answer (``holds``) and its
results with ``outcome`` below, so the checker never takes a report's
outcome labels on trust. Standard library only, and nothing here imports
qwed_ucp: the code that judges a release never runs the release's code.
"""

from __future__ import annotations

from typing import Any

# The implementations a check runs on.
IMPLEMENTATIONS = ("python", "express")
CHECKS = {"checkout": IMPLEMENTATIONS, "attestation": ("python",)}

# What a result means for the claim, by (holds, accepted).
VERDICTS = {
    (True, True): "proved",
    (True, False): "not_proved",
    (False, False): "caught",
    (False, True): "false_accept",
}
OUTCOMES = ("proved", "not_proved", "caught", "false_accept", "disagreement", "error")
FAILING_OUTCOMES = ("false_accept", "disagreement", "error")

# Statuses that mean the verifier did not reach a verdict: an exception it
# caught itself (ENGINE_ERROR), or one the runner caught (ERROR). A refusal
# for a reason (FAILED, UNVERIFIABLE, ...) is not an error.
ERROR_STATUSES = ("ERROR", "ENGINE_ERROR")

# The statuses a runner can write, by check: for a checkout, the verifier's
# TrustStatus names (tests/test_evals.py keeps them in step with qwed_ucp);
# for an attestation, what evals/python_runner.py names. Any other status,
# such as "undefined" from a verifier that gave none, is no verdict.
STATUSES = {
    "checkout": ("VERIFIED", "FAILED", "UNVERIFIABLE", "UNSUPPORTED", "PARTIAL", "ENGINE_ERROR", "QUARANTINED",
                 "ERROR"),
    "attestation": ("ACCEPTED", "REFUSED", "NOT_SIGNED", "ENGINE_ERROR", "ERROR"),
}
# The one status an accepted result can have: only VERIFIED is admitted, and
# only a token that verified is accepted.
ACCEPTING = {"checkout": "VERIFIED", "attestation": "ACCEPTED"}


def result_problem(check: str, result: Any) -> str | None:
    """Why ``result`` is not one implementation's result for ``check`` as a
    runner writes it ({status, accepted, error}), or None."""
    if not isinstance(result, dict):
        return "a result that is not an object"
    if set(result) != {"status", "accepted", "error"}:
        return "a result without exactly status, accepted and error"
    if result["status"] not in STATUSES[check]:
        return "a result whose status is not one the verifier gives"
    if type(result["accepted"]) is not bool:
        return "a result whose accepted is not true or false"
    if result["accepted"] and result["status"] != ACCEPTING[check]:
        return "an accepted result whose status does not accept"
    if result["error"] is not None and not isinstance(result["error"], str):
        return "a result whose error is not text"
    return None


def outcome(check: Any, holds: Any, results: Any, implementations: tuple[str, ...] = IMPLEMENTATIONS) -> str:
    """The outcome of one case: ``error`` unless ``holds`` is a bool and
    ``results`` holds a well-formed result for each implementation the
    check runs on and no other; then ``error`` if one did not reach a
    verdict, ``disagreement`` if they accepted differently, else the verdict
    for (holds, accepted).

    ``implementations`` narrows what is required, for a run without Node
    (Python only). The release check always requires both."""
    if not isinstance(check, str) or check not in CHECKS or type(holds) is not bool or not isinstance(results, dict):
        return "error"
    required = {i for i in CHECKS[check] if i in implementations}
    if not required or set(results) != required or any(result_problem(check, r) for r in results.values()):
        return "error"
    if any(r["error"] is not None or r["status"] in ERROR_STATUSES for r in results.values()):
        return "error"
    answers = {r["accepted"] for r in results.values()}
    if len(answers) > 1:
        return "disagreement"
    return VERDICTS[(holds, answers.pop())]
