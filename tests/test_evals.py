"""Soundness gate for evals/: no checkout claim that does not hold may be accepted.

Each case in evals/cases, and each basis fixture case with a known answer, is
a claim with a known answer. A "false accept" is a claim that does not hold
but that a verifier admitted; a "disagreement" is the Python verifier and the
Express middleware admitting differently; an "error" is no verdict. One of
any is enough to fail the build; add the case that exposed it to evals/cases
so it stays covered once fixed.

The cases run as eval.yml runs them: evals/python_runner.py (here in this
process) and evals/express_runner.js (under Node), judged by evals/run.py.
On GitHub Actions the Express half must run (ci.yml installs Node); where
Node is not installed (CircleCI, the Docker image) only the Python half is
judged.
"""

import ast
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from evals import python_runner
from evals.outcomes import ERROR_STATUSES, IMPLEMENTATIONS, OUTCOMES, outcome
from evals.run import (
    CHECKS,
    EXPRESS_RUNNER,
    FAILING_OUTCOMES,
    build,
    load_cases,
    read_results,
    runner_cases,
)

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {"id", "check", "claim", "holds", "input"}
NODE = shutil.which("node")
ON_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"


def python_results(cases):
    return read_results(python_runner.run_cases(runner_cases(cases)), "Python")


def express_results(cases):
    """The Express half, as eval.yml runs it: evals/express_runner.js under
    Node, on this checkout's middleware. None without Node."""
    if NODE is None:
        return None
    done = subprocess.run([NODE, str(EXPRESS_RUNNER), str(ROOT / "middleware" / "express" / "index.js")],
                          input=json.dumps(runner_cases(cases)), capture_output=True, text=True,
                          encoding="utf-8", timeout=600, check=True)
    return read_results(json.loads(done.stdout), "Express")


@pytest.fixture(scope="module")
def result():
    cases = load_cases()
    return build(cases, python_results(cases), express_results(cases))


def test_cases_are_well_formed():
    cases = load_cases()
    assert cases, "evals/cases holds no cases"
    for case in cases:
        missing = REQUIRED - case.keys()
        assert not missing, f"{case.get('id')}: missing {sorted(missing)}"
        assert type(case["holds"]) is bool, f"{case['id']}: holds must be true or false"
    # Every check is tried both ways, so none can drop out of the eval unnoticed.
    for check in CHECKS:
        answers = {c["holds"] for c in cases if c["check"] == check}
        assert answers == {True, False}, f"{check}: needs claims that hold and claims that do not"


@pytest.mark.parametrize("advisory", [
    "GHSA-4342-qxrc-jf58", "GHSA-g77m-w2x6-53mh", "GHSA-mccg-p55f-q8fp", "GHSA-qfqr-mpqv-rhrv",
])
def test_every_advisory_has_its_reproduction(advisory):
    # In evals/cases itself (the basis fixtures are tagged GHSA-g77m too, so
    # they do not count), and as a claim that does not hold: the false
    # VERIFIED the advisory reported.
    reproductions = [c for c in load_cases()
                     if c["file"].startswith("evals/cases/") and c.get("source") == advisory and c["holds"] is False]
    assert reproductions, advisory


def test_no_verifier_fails_to_reach_a_verdict(result):
    errors = [f"{r['id']}: {r['results']}" for r in result["cases"] if r["outcome"] == "error"]
    assert not errors, "no verdict for:\n" + "\n".join(errors)


def test_no_false_accepts(result):
    false = [f"{r['id']} ({r['check']}): {r['claim']} -> {r['results']}"
             for r in result["cases"] if r["outcome"] == "false_accept"]
    assert not false, "claims that do not hold were accepted:\n" + "\n".join(false)


def test_express_runs_wherever_ci_installs_node():
    if ON_GITHUB:
        assert NODE is not None, "ci.yml installs Node for the test job; the Express half must not be skipped"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_python_and_express_agree(result):
    assert result["implementations"] == list(IMPLEMENTATIONS)
    split = [f"{r['id']}: {r['results']}" for r in result["cases"] if r["outcome"] == "disagreement"]
    assert not split, "the Python verifier and the Express middleware admit differently:\n" + "\n".join(split)
    checkouts = [r for r in result["cases"] if r["check"] == "checkout"]
    assert checkouts
    assert all(set(r["results"]) == {"python", "express"} for r in checkouts)


def test_outcomes_add_up(result):
    totals = result["totals"]
    assert sum(totals[name] for name in OUTCOMES) == totals["cases"]
    assert not any(totals[name] for name in FAILING_OUTCOMES)


# --- What a result means ------------------------------------------------------

def _ok(accepted, status="VERIFIED"):
    return {"status": status, "accepted": accepted, "error": None}


@pytest.mark.parametrize(("holds", "accepted", "expected"), [
    (True, True, "proved"), (True, False, "not_proved"), (False, False, "caught"), (False, True, "false_accept"),
])
def test_an_agreed_verdict_is_judged_against_the_answer(holds, accepted, expected):
    results = {"python": _ok(accepted), "express": _ok(accepted)}
    assert outcome("checkout", holds, results) == expected


@pytest.mark.parametrize("holds", [True, False])
def test_python_and_express_admitting_differently_is_a_disagreement(holds):
    assert outcome("checkout", holds, {"python": _ok(True), "express": _ok(False)}) == "disagreement"


@pytest.mark.parametrize("status", ERROR_STATUSES)
@pytest.mark.parametrize("holds", [True, False])
def test_no_verdict_is_an_error_never_caught(status, holds):
    # A guard that raised ends in ENGINE_ERROR, which also denies; it must
    # count as an error, not as a caught false claim.
    results = {"python": _ok(False, status), "express": _ok(False, "FAILED")}
    assert outcome("checkout", holds, results) == "error"
    results = {"python": {"status": "FAILED", "accepted": False, "error": "boom"}, "express": _ok(False, "FAILED")}
    assert outcome("checkout", holds, results) == "error"


@pytest.mark.parametrize("results", [
    {},  # nothing ran
    {"python": _ok(False)},  # Express missing for a checkout case
    {"python": _ok(False), "express": _ok(False), "ruby": _ok(False)},  # an implementation the check has not
    {"python": None, "express": _ok(False)},
    {"python": {"status": "FAILED", "accepted": "false", "error": None}, "express": _ok(False)},
    {"python": {"status": "FAILED", "accepted": 0, "error": None}, "express": _ok(False)},
    {"python": {"accepted": False, "error": None}, "express": _ok(False)},
    {"python": {"status": "FAILED", "accepted": False, "error": 1}, "express": _ok(False)},
    # A result with no error key, or with a key no runner writes.
    {"python": {"status": "FAILED", "accepted": False}, "express": _ok(False)},
    {"python": {"status": "FAILED", "accepted": False, "error": None, "outcome": "caught"}, "express": _ok(False)},
    # A status no verifier gives: Express's String(undefined), a wrong case,
    # an attestation status on a checkout.
    {"python": _ok(False, "undefined"), "express": _ok(False)},
    {"python": _ok(False, "failed"), "express": _ok(False)},
    {"python": _ok(False, "REFUSED"), "express": _ok(False)},
    {"python": _ok(False, ""), "express": _ok(False)},
    {"python": _ok(False, None), "express": _ok(False)},
    # Accepted, with a status that does not accept.
    {"python": _ok(True, "FAILED"), "express": _ok(True, "FAILED")},
    {"python": _ok(True, "UNVERIFIABLE"), "express": _ok(True)},
    [], None, "caught",
], ids=repr)
def test_missing_or_malformed_results_are_errors(results):
    assert outcome("checkout", False, results) == "error"


@pytest.mark.parametrize(("check", "holds"), [("checkout", "false"), ("checkout", 0), ("checkout", None),
                                               ("refund", False), (None, False), (["checkout"], False),
                                               ({"checkout": 1}, False), ("Checkout", False)])
def test_a_case_with_no_known_answer_or_check_is_an_error(check, holds):
    assert outcome(check, holds, {"python": _ok(False), "express": _ok(False)}) == "error"


def test_python_only_runs_judge_the_python_half_only():
    assert outcome("checkout", False, {"python": _ok(False)}, ("python",)) == "caught"
    assert outcome("attestation", False, {"python": _ok(False, "REFUSED")}) == "caught"
    assert outcome("attestation", False, {"python": _ok(False, "REFUSED"), "express": _ok(False, "REFUSED")}) == "error"


def test_a_runner_that_misses_a_case_leaves_it_with_no_verdict():
    cases = [c for c in load_cases() if c["id"] in ("4342-control", "g77m-minor-tax-800")]
    python = read_results({"results": []}, "Python")
    express = read_results({"results": []}, "Express")
    assert {r["id"]: r["outcome"] for r in build(cases, python, express)["cases"]} == {
        "4342-control": "error", "g77m-minor-tax-800": "error"}


@pytest.mark.parametrize("data", [
    None, [], {}, {"results": {}}, {"results": [{"status": "VERIFIED"}]},
    {"results": [{"id": "", "accepted": True}]},
    {"results": [{"id": "a", "accepted": True}, {"id": "a", "accepted": False}]},
    {"results": ["a"]},
], ids=repr)
def test_runner_output_that_is_not_a_runner_s_is_refused(data):
    with pytest.raises(ValueError):
        read_results(data, "Python")


def _judged(row):
    """A runner's row as the report path reads it (read_results), so the
    result outcome() sees is the one a report would hold."""
    return read_results({"results": [row]}, "Python")["results"][row["id"]]


def test_the_python_runner_reports_an_engine_error(monkeypatch):
    # A guard that raises is caught by UCPVerifier as ENGINE_ERROR; the
    # runner passes that status on, and the eval counts it as an error.
    from qwed_ucp.guards.money import MoneyGuard

    def boom(self, checkout):
        raise RuntimeError("guard crashed")

    monkeypatch.setattr(MoneyGuard, "verify", boom)
    case = next(c for c in load_cases() if c["id"] == "g77m-minor-tax-800")
    checkout = _judged(python_runner.run_case({"id": "x", "check": "checkout", "input": case["input"]}))
    assert checkout == {"status": "ENGINE_ERROR", "accepted": False, "error": None}
    express = _ok(False, "FAILED")
    assert outcome("checkout", False, {"python": checkout, "express": express}) == "error"
    # The status alone makes it an error: the same row refused for a reason is caught.
    assert outcome("checkout", False, {"python": {**checkout, "status": "FAILED"}, "express": express}) == "caught"
    attestation = _judged(python_runner.run_case({"id": "x", "check": "attestation",
                                                  "input": {"options": {}, "signed": case["input"]["checkout"]}}))
    assert attestation == {"status": "ENGINE_ERROR", "accepted": False, "error": None}
    assert outcome("attestation", False, {"python": attestation}) == "error"
    assert outcome("attestation", False, {"python": {**attestation, "status": "NOT_SIGNED"}}) == "caught"


def test_an_engine_error_inside_signing_is_an_error(monkeypatch):
    # The runner makes no check of its own before signing: the status
    # sign_checkout returns is the one the verifier it signed with reached.
    from qwed_ucp.guards.attestation import AttestationGuard

    real = AttestationGuard._verify_snapshot

    def crashing(self, checkout):
        snapshot, derived, _ = real(self, checkout)
        from qwed_ucp.types import TrustStatus

        derived.status, derived.verified = TrustStatus.ENGINE_ERROR, False
        return snapshot, derived, False

    monkeypatch.setattr(AttestationGuard, "_verify_snapshot", crashing)
    case = next(c for c in load_cases() if c["id"] == "qfqr-control")
    row = _judged(python_runner.run_case({"id": "x", "check": "attestation", "input": case["input"]}))
    assert row == {"status": "ENGINE_ERROR", "accepted": False, "error": None}
    assert outcome("attestation", True, {"python": row}) == "error"
    # The status alone makes it an error: the same row not signed for a reason is not proved.
    assert outcome("attestation", True, {"python": {**row, "status": "NOT_SIGNED"}}) == "not_proved"


def test_the_python_runner_reports_an_exception():
    row = python_runner.run_case({"id": "x", "check": "checkout",
                                  "input": {"options": {"amount_format": "?"}, "checkout": {}}})
    assert row["status"] == "ERROR"
    assert row["error"]
    assert outcome("checkout", False, {"python": _judged(row), "express": _ok(False, "FAILED")}) == "error"


# --- What runs where ----------------------------------------------------------

@pytest.mark.parametrize("name", ["run.py", "release_check.py", "outcomes.py"])
def test_the_judging_code_never_imports_qwed_ucp_or_starts_a_process(name):
    # eval.yml's report and attest jobs run these on the release's raw
    # results; none of the release's code may run there.
    text = (ROOT / "evals" / name).read_text(encoding="utf-8")
    tree = ast.parse(text)
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not imported & {"qwed_ucp", "subprocess", "multiprocessing", "importlib", "runpy"}, imported
    for call in ("os.system", "os.popen", "os.exec", "os.spawn", "__import__", "exec(", "eval("):
        assert call not in text, (name, call)


def test_the_statuses_a_checkout_can_have_are_the_verifier_s():
    from evals.outcomes import ACCEPTING, STATUSES
    from qwed_ucp import TrustStatus

    assert set(STATUSES["checkout"]) == {s.name for s in TrustStatus} | {"ERROR"}
    assert set(ERROR_STATUSES) <= set(STATUSES["checkout"]) & set(STATUSES["attestation"])
    assert all(ACCEPTING[check] in STATUSES[check] for check in STATUSES)


@pytest.mark.parametrize("status", ["VERIFIED", "FAILED", "UNVERIFIABLE", "PARTIAL"])
def test_an_attestation_judged_with_a_checkout_status_is_an_error(status):
    assert outcome("attestation", False, {"python": _ok(False, status)}) == "error"


@pytest.mark.parametrize("row", [
    {"id": "a", "status": "VERIFIED", "accepted": True},  # error left out
    {"id": "a", "status": "VERIFIED", "accepted": True, "error": None, "bogus": 1},  # a key no runner writes
    {"id": "a", "status": "VERIFIED", "accepted": True, "error": None, "outcome": "proved"},
])
def test_a_runner_row_is_judged_as_written(row):
    from evals import run

    read = run.read_results({"results": [row]}, "Express")["results"]["a"]
    assert read == {k: v for k, v in row.items() if k != "id"}
    assert outcome("checkout", True, {"python": _ok(True), "express": read}) == "error"


def test_a_well_formed_runner_row_is_judged():
    from evals import run

    read = run.read_results({"results": [{"id": "a", "status": "VERIFIED", "accepted": True, "error": None}]},
                            "Express")["results"]["a"]
    assert outcome("checkout", True, {"python": _ok(True), "express": read}) == "proved"
