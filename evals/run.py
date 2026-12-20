"""Soundness eval: qwed-ucp's verifiers on checkouts with a known answer.

Every case is a claim about a checkout with a known answer (``holds``: true
or false) and the check that decides it:

- ``checkout``: the checkout's amounts, line items and state follow from it,
  in the case's reading context. Run through the Python verifier and the
  Express middleware; each accepts when its Verification Context document
  admits the checkout.
- ``attestation``: a token ``AttestationGuard`` issues for the ``signed``
  checkout is accepted for the ``presented`` one. Python only.

The cases are ``evals/cases/*.json`` and, read in place, the hand-written
verdicts of ``tests/fixtures/basis_parity*.json``: a fixture case whose
verdicts are all ``VERIFIED`` holds, one with a ``FAILED`` verdict does not,
and one with an ``UNVERIFIABLE`` verdict has no known answer and is left out.

This module never imports qwed_ucp and starts no process: the code under
check runs only in the two runners, each in its own process, and this module
reads what they wrote. That is how eval.yml keeps the release's code away
from the report: its eval-python and eval-express jobs each run one runner,
and its report job, which runs none of the release's code, builds the
report here. Its attest job then checks the report again, attests it and
attaches it to the draft.

    python -m evals.run --runner-cases cases.json
    PYTHONPATH=src python evals/python_runner.py < cases.json > python-results.json
    node evals/express_runner.js middleware/express/index.js < cases.json > express-results.json
    python -m evals.run --python-results python-results.json \\
        --express-results express-results.json --commit "$(git rev-parse HEAD)" --json

The outcomes that fail a run are ``false_accept`` (a claim that does not
hold, accepted), ``disagreement`` (Python and Express admit differently) and
``error`` (no verdict: an exception, ENGINE_ERROR, or a missing or malformed
result). Without ``--express-results`` only the Python half is judged, and
the report says so (``implementations``); a release report needs both.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evals.outcomes import CHECKS, FAILING_OUTCOMES, IMPLEMENTATIONS, OUTCOMES, outcome
from evals.release_check import CheckError, confined, load_json

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
FIXTURES = ROOT.parent / "tests" / "fixtures"
PYTHON_RUNNER = ROOT / "python_runner.py"
EXPRESS_RUNNER = ROOT / "express_runner.js"
SCHEMA = "qwed-ucp-eval/1"
REPORT = "eval-results.json"
# A runner's output for a few hundred cases is well under 1 MB.
MAX_RESULTS_BYTES = 10_000_000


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
        if type(case["holds"]) is not bool:
            raise ValueError(f"{case['id']}: holds must be true or false")
    return cases


def runner_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the runners read: each case's id, check and input, and not its answer."""
    return [{"id": c["id"], "check": c["check"], "input": c["input"]} for c in cases]


# --- Results -----------------------------------------------------------------

def read_results(data: Any, name: str) -> dict[str, Any]:
    """A runner's output: an object with a list of results, each with an id
    of its own. The results themselves are kept as written; outcome() judges
    them. Raises ValueError otherwise."""
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError(f"the {name} results are not a runner's output")
    results: dict[str, Any] = {}
    for row in data["results"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] or row["id"] in results:
            raise ValueError(f"the {name} results hold an entry with no id, or an id twice")
        # The row as written, less its id: a key left out stays out and an
        # extra key stays in, so outcome() counts either as malformed.
        results[row["id"]] = {k: v for k, v in row.items() if k != "id"}
    return {**{k: v for k, v in data.items() if k != "results"}, "results": results}


def build(cases: list[dict[str, Any]], python: dict[str, Any], express: dict[str, Any] | None) -> dict[str, Any]:
    """Each case with its results and outcome, and the totals. Without
    ``express``, only the Python half is judged."""
    implementations = IMPLEMENTATIONS if express is not None else ("python",)
    given = {"python": python["results"], "express": (express or {}).get("results", {})}
    rows = []
    for case in cases:
        results = {
            implementation: given[implementation].get(case["id"])
            for implementation in CHECKS[case["check"]] if implementation in implementations
        }
        rows.append({
            "id": case["id"],
            "check": case["check"],
            "claim": case["claim"],
            "holds": case["holds"],
            "outcome": outcome(case["check"], case["holds"], results, implementations),
            "results": results,
            "source": case.get("source"),
            "file": case["file"],
        })
    return {
        "implementations": list(implementations),
        "qwed_ucp_version": python.get("qwed_ucp_version"),
        "python": python.get("python"),
        "middleware_version": (express or {}).get("middleware_version"),
        "node": (express or {}).get("node"),
        "cases": rows,
        **summarise(rows),
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def tally(subset: list[dict[str, Any]]) -> dict[str, int]:
        out = {"cases": len(subset), "holds": sum(r["holds"] for r in subset)}
        out["does_not_hold"] = out["cases"] - out["holds"]
        for name in OUTCOMES:
            out[name] = sum(r["outcome"] == name for r in subset)
        return out

    statuses: dict[str, dict[str, int]] = {}
    for row in rows:
        for implementation, result in row["results"].items():
            status = str(result.get("status")) if isinstance(result, dict) else "MISSING"
            counts = statuses.setdefault(implementation, {})
            counts[status] = counts.get(status, 0) + 1
    return {
        "totals": tally(rows),
        "by_check": {check: tally([r for r in rows if r["check"] == check]) for check in sorted(CHECKS)},
        "statuses": {k: dict(sorted(v.items())) for k, v in sorted(statuses.items())},
    }


def report(result: dict[str, Any], commit: str | None) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        # Given by the caller (eval.yml: the draft's commit), never read
        # from the checkout under check.
        "commit": commit,
        "evaluator_python": platform.python_version(),
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "command": "python -m evals.run --python-results ... --express-results ... --commit ... --json",
        **result,
    }


def _load(path: Path, name: str) -> dict[str, Any]:
    try:
        return read_results(load_json(path, MAX_RESULTS_BYTES), name)
    except CheckError as exc:
        raise ValueError(exc.reason) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runner-cases", type=Path, help="write the cases the runners read to this file, and stop")
    parser.add_argument("--python-results", type=Path, help="evals/python_runner.py's output")
    parser.add_argument("--express-results", type=Path, help="evals/express_runner.js's output")
    parser.add_argument("--commit", help="the commit under check, recorded in the report")
    parser.add_argument("--json", action="store_true", help=f"also write the full report to ./{REPORT}")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.runner_cases:
        try:
            target = confined(args.runner_cases)
        except CheckError as exc:
            parser.error(exc.reason)
        target.write_text(json.dumps(runner_cases(cases)), encoding="utf-8")
        return 0
    if not args.python_results:
        parser.error("--python-results is required to judge the cases (see --runner-cases)")
    python = _load(args.python_results, "Python")
    express = _load(args.express_results, "Express") if args.express_results else None
    data = report(build(cases, python, express), args.commit)
    if args.json:
        Path(REPORT).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")

    t = data["totals"]
    print(f"{t['cases']} claims: {t['holds']} hold, {t['does_not_hold']} do not ({', '.join(data['implementations'])}).")
    print(f"  proved {t['proved']}, not proved {t['not_proved']}, caught {t['caught']}, "
          f"false accepts {t['false_accept']}, disagreements {t['disagreement']}, errors {t['error']}")
    for check, c in data["by_check"].items():
        print(f"  {check:<12} {c['cases']:>4} claims  proved {c['proved']}/{c['holds']}  "
              f"caught {c['caught']}/{c['does_not_hold']}  false accepts {c['false_accept']}")
    for row in data["cases"]:
        if row["outcome"] in FAILING_OUTCOMES:
            print(f"{row['outcome'].upper()} {row['id']}: {row['claim']} {row['results']}", file=sys.stderr)
    return 1 if any(t[name] for name in FAILING_OUTCOMES) else 0


if __name__ == "__main__":
    sys.exit(main())
