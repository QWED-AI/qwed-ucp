"""Shared verdicts for the Python guards and the Express middleware (GHSA-g77m).

tests/fixtures/basis_parity*.json list checkouts with the verdict the Money
Guard and the Line Items Guard (and, where a case gives one, the State Guard)
must reach, read in the case's context: ``amount_format`` and, where given,
``spec_version`` and ``rounding_mode``. middleware/express/test.js asserts the
same files against the Express guards, so the two implementations agree on
every case. The expected verdicts are written by hand. The cases are split
into files of under 100,000 characters (basis_parity.json, the decimal
format; basis_parity_ucp_*.json, the minor format) so that size-limited
scanners read all of them.
"""

import json
from pathlib import Path

import pytest

from qwed_ucp.guards.line_items import LineItemsGuard
from qwed_ucp.guards.money import MoneyGuard
from qwed_ucp.guards.state import StateGuard

FIXTURES = sorted((Path(__file__).resolve().parent / "fixtures").glob("basis_parity*.json"))
CASES = [case for fixture in FIXTURES for case in json.loads(fixture.read_text(encoding="utf-8"))["cases"]]


def test_every_fixture_file_is_read_and_small_enough_to_scan():
    assert [f.name for f in FIXTURES][:2] == ["basis_parity.json", "basis_parity_ucp_1.json"]
    for fixture in FIXTURES:
        assert len(fixture.read_text(encoding="utf-8")) < 100_000, fixture.name


def test_case_names_are_unique():
    names = [case["name"] for case in CASES]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_python_guards_match_the_fixture(case):
    context = case["context"]
    expected = {"money": case["money"], "line_items": case.get("line_items", "VERIFIED")}
    got = {
        "money": MoneyGuard(**context).verify(case["checkout"]).status.name,
        "line_items": LineItemsGuard(**context).verify(case["checkout"]).status.name,
    }
    if "state" in case:
        expected["state"] = case["state"]
        got["state"] = StateGuard(**context).verify(case["checkout"]).status.name
    assert got == expected


def test_every_case_names_its_amount_format():
    assert all(case["context"]["amount_format"] in ("minor", "decimal") for case in CASES)


def test_cases_a_to_i_of_issue_77_are_in_the_fixture():
    names = {case["name"] for case in CASES}
    for letter in "ABCDEFGHI":
        assert any(name.startswith(f"minor: {letter}:") for name in names), letter
