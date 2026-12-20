"""Soundness eval: run qwed-ucp's verifiers on checkouts with a known answer.

    python -m evals.run           # print a summary
    python -m evals.run --json    # also write eval-results.json here

Every case is a claim about a checkout with a known answer (``holds``: true
or false) and the check that decides it:

- ``checkout``: the checkout's amounts, line items and state follow from it,
  in the case's reading context. Run through the Python verifier
  (``UCPVerifier.verify_checkout``) and the Express middleware
  (``verifyCheckoutLocally``); each accepts when its Verification Context
  document's admission is ``ADMIT``.
- ``attestation``: a token ``AttestationGuard`` issues for the ``signed``
  checkout is accepted by ``verify_attestation`` for the ``presented`` one.
  Python only: the Express middleware issues no tokens.

The cases are ``evals/cases/*.json`` and, read in place, the hand-written
verdicts of ``tests/fixtures/basis_parity*.json``: a fixture case whose
verdicts are all ``VERIFIED`` holds, one with a ``FAILED`` verdict does not,
and one with an ``UNVERIFIABLE`` verdict has no known answer and is left out.

The numbers that matter are ``false_accept`` (a claim that does not hold,
accepted), ``disagreement`` (Python and Express admit differently) and
``error`` (a verifier raised). Each must be zero; ``tests/test_evals.py``
fails the build otherwise, and ``evals/release_check.py`` refuses a release
report that has any. "Not proved" (a claim that holds, not accepted) is
allowed: qwed-ucp fails closed.

The verifiers under check are the installed ``qwed_ucp`` and the Express
middleware of the same checkout (``middleware/express`` next to its
``src/``), or ``--express``. A release evaluation needs both; without Node
the Express results are errors.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
FIXTURES = ROOT.parent / "tests" / "fixtures"
EXPRESS_RUNNER = ROOT / "express_runner.js"
SCHEMA = "qwed-ucp-eval/1"
REPORT = "eval-results.json"
IMPLEMENTATIONS = ("python", "express")
CHECKS = {"checkout": IMPLEMENTATIONS, "attestation": ("python",)}

# What a result means for the claim, by (holds, accepted).
OUTCOMES = {
    (True, True): "proved",
    (True, False): "not_proved",
    (False, False): "caught",
    (False, True): "false_accept",
}
ALL_OUTCOMES = ("proved", "not_proved", "caught", "false_accept", "disagreement", "error")
FAILING_OUTCOMES = ("false_accept", "disagreement", "error")


# --- Cases -------------------------------------------------------------------

def _fixture_holds(case: dict[str, Any]) -> bool | None:
    """True if every verdict a basis fixture case gives is VERIFIED, False if
    one is FAILED, None (no known answer) if one is UNVERIFIABLE."""
    verdicts = [case["money"], case.get("line_items", "VERIFIED")]
    if "state" in case:
        verdicts.append(case["state"])
    if "UNVERIFIABLE" in verdicts:
        return None
    return all(v == "VERIFIED" for v in verdicts)


def _fixture_cases() -> list[dict[str, Any]]:
    cases = []
    for path in sorted(FIXTURES.glob("basis_parity*.json")):
        for case in json.loads(path.read_text(encoding="utf-8"))["cases"]:
            holds = _fixture_holds(case)
            if holds is None:
                continue
            cases.append({
                "id": f"basis: {case['name']}",
                "check": "checkout",
                "claim": f"the checkout's amounts follow from their basis ({case['name']})",
                "input": {"options": case["context"], "checkout": case["checkout"]},
                "holds": holds,
                "source": "GHSA-g77m-w2x6-53mh",
                "file": f"tests/fixtures/{path.name}",
            })
    return cases


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for path in sorted(CASES.glob("*.json")):
        for case in json.loads(path.read_text(encoding="utf-8")):
            case.setdefault("file", f"evals/cases/{path.name}")
            cases.append(case)
    cases.extend(_fixture_cases())
    ids = [c["id"] for c in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case ids: {duplicates}")
    for case in cases:
        if case["check"] not in CHECKS:
            raise ValueError(f"{case['id']}: unknown check {case['check']!r}")
    return cases


# --- The verifiers under check -----------------------------------------------

def _python_checkout(given: dict[str, Any]) -> tuple[str, bool]:
    from qwed_ucp import UCPVerifier

    result = UCPVerifier(**given.get("options", {})).verify_checkout(given["checkout"])
    document = result.to_verification_context()
    return result.status.name, document["context"]["decision"]["admission"] == "ADMIT"


def _python_attestation(given: dict[str, Any]) -> tuple[str, bool]:
    from qwed_ucp import AttestationGuard

    # A key made for this run only: no key material is stored.
    guard = AttestationGuard(secret_key=secrets.token_hex(32), **given.get("options", {}))
    signed = guard.sign_checkout(given["signed"], None, transaction_attempt_id="eval", request_nonce="eval")
    if not signed.token:
        return "NOT_SIGNED", False
    checked = guard.verify_attestation(
        signed.token, expected_transaction_attempt_id="eval", expected_request_nonce="eval",
        expected_checkout=given.get("presented", given["signed"]), consume=False)
    return ("ACCEPTED", True) if checked.verified is True else ("REFUSED", False)


PYTHON = {"checkout": _python_checkout, "attestation": _python_attestation}


def _checkout_under_check() -> Path | None:
    """The checkout the imported qwed_ucp comes from (src/qwed_ucp/__init__.py),
    or None for an installed wheel or when qwed_ucp cannot be imported."""
    try:
        import qwed_ucp
    except ImportError:
        return None
    top = Path(qwed_ucp.__file__).resolve().parents[2]
    return top if (top / "pyproject.toml").is_file() else None


def default_express() -> Path | None:
    top = _checkout_under_check()
    return top / "middleware" / "express" if top is not None else None


def _node() -> str | None:
    return shutil.which("node")


def _run_express(cases: list[dict[str, Any]], express: Path | None) -> dict[str, dict[str, Any]]:
    """Each checkout case's Express result, by id. Without Node, or without
    the middleware, every result is an error."""
    node = _node()
    entry = express / "index.js" if express is not None else None
    problem = None
    if node is None:
        problem = "node is not installed"
    elif entry is None or not entry.is_file():
        problem = f"no Express middleware at {entry}"
    if problem:
        return {c["id"]: {"status": "ERROR", "accepted": False, "error": problem} for c in cases}
    payload = json.dumps([{"id": c["id"], **c["input"]} for c in cases])
    done = subprocess.run([node, str(EXPRESS_RUNNER), str(entry)], input=payload, capture_output=True,
                          text=True, encoding="utf-8", timeout=600, check=False)
    if done.returncode != 0:
        error = f"the Express runner exited {done.returncode}: {done.stderr.strip()[:500]}"
        return {c["id"]: {"status": "ERROR", "accepted": False, "error": error} for c in cases}
    return {row["id"]: {"status": row["status"], "accepted": row["accepted"] is True, "error": row["error"]}
            for row in json.loads(done.stdout)}


# --- Running and summing up ---------------------------------------------------

def _python_result(case: dict[str, Any]) -> dict[str, Any]:
    try:
        status, accepted = PYTHON[case["check"]](case["input"])
        return {"status": status, "accepted": accepted, "error": None}
    except Exception as exc:  # a verifier that raises has not accepted anything
        return {"status": "ERROR", "accepted": False, "error": f"{type(exc).__name__}: {exc}"}


def _outcome(holds: bool, results: dict[str, dict[str, Any]]) -> tuple[str, bool | None]:
    if any(r["error"] for r in results.values()):
        return "error", False
    answers = {r["accepted"] for r in results.values()}
    if len(answers) > 1:
        return "disagreement", None
    accepted = answers.pop()
    return OUTCOMES[(holds, accepted)], accepted


def run(cases: list[dict[str, Any]], implementations: tuple[str, ...] = IMPLEMENTATIONS,
        express: Path | None = None) -> dict[str, Any]:
    express_results: dict[str, dict[str, Any]] = {}
    if "express" in implementations:
        checkouts = [c for c in cases if "express" in CHECKS[c["check"]]]
        express_results = _run_express(checkouts, express if express is not None else default_express())
    rows = []
    for case in cases:
        results = {}
        for implementation in CHECKS[case["check"]]:
            if implementation not in implementations:
                continue
            results[implementation] = (_python_result(case) if implementation == "python"
                                       else express_results[case["id"]])
        holds = case["holds"]
        outcome, accepted = _outcome(holds, results)
        rows.append({
            "id": case["id"],
            "check": case["check"],
            "claim": case["claim"],
            "holds": holds,
            "accepted": accepted,
            "outcome": outcome,
            "results": results,
            "source": case.get("source"),
            "file": case["file"],
        })
    return {"implementations": list(implementations), "cases": rows, **summarise(rows)}


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def tally(subset: list[dict[str, Any]]) -> dict[str, int]:
        out = {"cases": len(subset), "holds": sum(r["holds"] for r in subset)}
        out["does_not_hold"] = out["cases"] - out["holds"]
        for name in ALL_OUTCOMES:
            out[name] = sum(r["outcome"] == name for r in subset)
        return out

    statuses: dict[str, dict[str, int]] = {}
    for row in rows:
        for implementation, result in row["results"].items():
            counts = statuses.setdefault(implementation, {})
            counts[result["status"]] = counts.get(result["status"], 0) + 1
    return {
        "totals": tally(rows),
        "by_check": {check: tally([r for r in rows if r["check"] == check]) for check in sorted(CHECKS)},
        "statuses": {k: dict(sorted(v.items())) for k, v in sorted(statuses.items())},
    }


# --- The report ----------------------------------------------------------------

def _git_dirs(top: Path) -> list[Path]:
    """The git directory of a checkout, then its common directory if it has one."""
    git = top / ".git"
    if git.is_file():
        pointer = git.read_text(encoding="utf-8").strip()
        if pointer.startswith("gitdir: "):
            git = (top / pointer[len("gitdir: "):]).resolve()
    dirs = [git]
    common = git / "commondir"
    if common.is_file():
        dirs.append((git / common.read_text(encoding="utf-8").strip()).resolve())
    return dirs


def _checkout_head(top: Path) -> str | None:
    """The commit checked out at ``top``, read from git's files without starting a process."""
    try:
        dirs = _git_dirs(top)
        head = (dirs[0] / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        ref = head[len("ref: "):]
        for d in dirs:
            if (d / ref).is_file():
                return (d / ref).read_text(encoding="utf-8").strip()
            packed = d / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref):
                        return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


def _commit() -> str | None:
    """The commit under check: the HEAD of the checkout qwed_ucp is imported
    from, else GITHUB_SHA. For a release, eval.yml runs main's evaluator on
    the release commit's verifiers, and GITHUB_SHA names main's commit."""
    top = _checkout_under_check()
    head = _checkout_head(top) if top is not None else None
    return head or os.environ.get("GITHUB_SHA") or None


def _express_version(express: Path | None) -> str | None:
    try:
        return json.loads((express / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, TypeError, ValueError, KeyError):
        return None


def _node_version() -> str | None:
    node = _node()
    if node is None:
        return None
    done = subprocess.run([node, "--version"], capture_output=True, text=True, check=False)
    return done.stdout.strip() or None


def report(result: dict[str, Any], express: Path | None) -> dict[str, Any]:
    try:
        version = metadata.version("qwed-ucp")
    except metadata.PackageNotFoundError:
        version = None
    return {
        "schema": SCHEMA,
        "qwed_ucp_version": version,
        "express_version": _express_version(express),
        "commit": _commit(),
        "python": platform.python_version(),
        "node": _node_version(),
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "command": "python -m evals.run --json",
        **result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help=f"also write the full report to ./{REPORT}")
    parser.add_argument("--express", type=Path, help="the Express middleware to check (default: the checkout's)")
    args = parser.parse_args(argv)

    express = args.express or default_express()
    data = report(run(load_cases(), express=express), express)
    if args.json:
        Path(REPORT).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")

    t = data["totals"]
    print(f"{t['cases']} claims: {t['holds']} hold, {t['does_not_hold']} do not.")
    print(f"  proved {t['proved']}, not proved {t['not_proved']}, caught {t['caught']}, "
          f"false accepts {t['false_accept']}, disagreements {t['disagreement']}, errors {t['error']}")
    for check, c in data["by_check"].items():
        print(f"  {check:<12} {c['cases']:>4} claims  proved {c['proved']}/{c['holds']}  "
              f"caught {c['caught']}/{c['does_not_hold']}  false accepts {c['false_accept']}")
    for row in data["cases"]:
        if row["outcome"] in FAILING_OUTCOMES:
            detail = {k: (v["status"], v["error"]) for k, v in row["results"].items()}
            print(f"{row['outcome'].upper()} {row['id']}: {row['claim']} {detail}", file=sys.stderr)
    return 1 if any(t[name] for name in FAILING_OUTCOMES) else 0


if __name__ == "__main__":
    sys.exit(main())
