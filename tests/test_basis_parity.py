"""Shared verdicts for the Python guards and the Express middleware (GHSA-g77m).

tests/fixtures/basis_parity.json lists checkouts with the verdict the Money
Guard and the Line Items Guard must reach. middleware/express/test.js asserts
the same file against the Express guards, so the two implementations agree on
every case.
"""

import json
from pathlib import Path

import pytest

from qwed_ucp.guards.line_items import LineItemsGuard
from qwed_ucp.guards.money import MoneyGuard

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "basis_parity.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def test_case_names_are_unique():
    names = [case["name"] for case in CASES]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_python_guards_match_the_fixture(case):
    expected = {"money": case["money"], "line_items": case.get("line_items", "VERIFIED")}
    got = {
        "money": MoneyGuard().verify(case["checkout"]).status.name,
        "line_items": LineItemsGuard().verify(case["checkout"]).status.name,
    }
    assert got == expected
