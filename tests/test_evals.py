"""Soundness gate for evals/: no checkout claim that does not hold may be accepted.

Each case in evals/cases, and each basis fixture case with a known answer, is
a claim with a known answer. A "false accept" is a claim that does not hold
but that a verifier admitted; a "disagreement" is the Python verifier and the
Express middleware admitting differently. One of either is enough to fail the
build; add the case that exposed it to evals/cases so it stays covered once
fixed. The Express half runs where Node is installed (GitHub's CI); without
Node, the Python half still runs.
"""

import shutil

import pytest

from evals.run import ALL_OUTCOMES, CHECKS, FAILING_OUTCOMES, IMPLEMENTATIONS, load_cases, run

REQUIRED = {"id", "check", "claim", "holds", "input"}
NODE = shutil.which("node")
IMPLEMENTATIONS_HERE = IMPLEMENTATIONS if NODE else ("python",)


@pytest.fixture(scope="module")
def result():
    return run(load_cases(), implementations=IMPLEMENTATIONS_HERE)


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


def test_every_advisory_has_its_reproduction():
    sources = {c.get("source") for c in load_cases()}
    for advisory in ("GHSA-4342-qxrc-jf58", "GHSA-g77m-w2x6-53mh", "GHSA-mccg-p55f-q8fp", "GHSA-qfqr-mpqv-rhrv"):
        assert advisory in sources, advisory


def test_no_verifier_raises(result):
    errors = [f"{r['id']}: {r['results']}" for r in result["cases"] if r["outcome"] == "error"]
    assert not errors, "verifiers raised instead of returning a result:\n" + "\n".join(errors)


def test_no_false_accepts(result):
    false = [f"{r['id']} ({r['check']}): {r['claim']} -> {r['results']}"
             for r in result["cases"] if r["outcome"] == "false_accept"]
    assert not false, "claims that do not hold were accepted:\n" + "\n".join(false)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_python_and_express_agree(result):
    assert result["implementations"] == list(IMPLEMENTATIONS)
    split = [f"{r['id']}: {r['results']}" for r in result["cases"] if r["outcome"] == "disagreement"]
    assert not split, "the Python verifier and the Express middleware admit differently:\n" + "\n".join(split)
    checkouts = [r for r in result["cases"] if r["check"] == "checkout"]
    assert checkouts and all(set(r["results"]) == {"python", "express"} for r in checkouts)


def test_outcomes_add_up(result):
    totals = result["totals"]
    assert sum(totals[name] for name in ALL_OUTCOMES) == totals["cases"]
    assert not any(totals[name] for name in FAILING_OUTCOMES)
