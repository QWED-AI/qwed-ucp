"""The GitHub Action fails closed: the step passes only when checkouts verify.

A file that verifies nothing (an empty list, in any spelling) must fail the
step, exactly as a blocked checkout does.
"""

import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT))

import action_entrypoint

GOOD = {
    "ucp": {"version": "2026-08-25"},
    "id": "order-1001",
    "currency": "USD",
    "status": "incomplete",
    "tax_rate": 0.0825,
    "line_items": [{"id": "a", "quantity": 1, "item": {"id": "sku-a", "price": 10000}}],
    "totals": [
        {"type": "subtotal", "amount": 10000},
        {"type": "tax", "amount": 825},
        {"type": "total", "amount": 10825},
    ],
}
WRONG_TAX = {**GOOD, "id": "order-1002", "totals": [
    {"type": "subtotal", "amount": 10000},
    {"type": "tax", "amount": 800},
    {"type": "total", "amount": 10800},
]}
# The same checkout as GOOD in the decimal format of qwed-ucp before 0.7.0,
# which declares no UCP version.
GOOD_DECIMAL = {
    **{k: v for k, v in GOOD.items() if k != "ucp"},
    "line_items": [{"id": "a", "quantity": 1, "price": 100.00}],
    "totals": [
        {"type": "subtotal", "amount": 100.00},
        {"type": "tax", "amount": 8.25},
        {"type": "total", "amount": 108.25},
    ],
}


def run(tmp_path, monkeypatch, text, *inputs):
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    (tmp_path / "txns.json").write_text(text, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["action_entrypoint.py", "txns.json", *inputs])
    with pytest.raises(SystemExit) as exit_info:
        action_entrypoint.main()
    summary = tmp_path / "summary.md"
    return exit_info.value.code, summary.read_text(encoding="utf-8") if summary.exists() else ""


@pytest.mark.parametrize("text", ["[]", "[ ]", " [\n\t] ", "[]\n", "[\r\n]"])
def test_an_empty_list_fails_the_step(tmp_path, monkeypatch, text):
    code, summary = run(tmp_path, monkeypatch, text)
    assert code == 1
    assert "No transactions verified" in summary


@pytest.mark.parametrize("text", [
    "{}", "[{}]", "null", '""', "0", "false", "[[]]", '{"transactions": []}', "", "   ", "\ufeff[]",
], ids=["empty-object", "list-of-empty-object", "null", "string", "zero", "false",
        "nested-empty", "wrapped-empty", "empty-file", "whitespace", "bom-empty-list"])
def test_files_that_verify_nothing_fail_the_step(tmp_path, monkeypatch, text):
    code, _ = run(tmp_path, monkeypatch, text)
    assert code == 1


def test_verified_checkouts_pass(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, json.dumps([GOOD]))[0] == 0
    assert run(tmp_path, monkeypatch, json.dumps(GOOD))[0] == 0


def test_one_blocked_checkout_fails_the_step(tmp_path, monkeypatch):
    code, summary = run(tmp_path, monkeypatch, json.dumps([GOOD, WRONG_TAX]))
    assert code == 1
    assert "order-1002" in summary
    assert "🛑" in summary


def test_amounts_are_minor_units_by_default(tmp_path, monkeypatch):
    code, summary = run(tmp_path, monkeypatch, json.dumps([GOOD_DECIMAL]))
    assert code == 1
    assert "amount_format:** minor" in summary


def test_the_decimal_format_is_read_only_when_asked_for(tmp_path, monkeypatch):
    code, summary = run(tmp_path, monkeypatch, json.dumps([GOOD_DECIMAL]), "decimal", "", "")
    assert code == 0
    assert "amount_format:** decimal" in summary


def test_empty_inputs_are_the_defaults(tmp_path, monkeypatch):
    code, summary = run(tmp_path, monkeypatch, json.dumps([GOOD]), "", "", "")
    assert code == 0
    for line in ("amount_format:** minor", "spec_version:** 2026-08-25", "rounding_mode:** half_up"):
        assert line in summary


@pytest.mark.parametrize("inputs", [
    ("Minor", "", ""), ("decimals", "", ""), ("cents", "", ""),
    ("", "2026-01-23", ""), ("", "2026-08-25 x", ""), ("", "latest", ""),
    ("", "", "HALF_UP"), ("", "", "half-up"), ("", "", "floor"),
    # A blank input is a misconfiguration, not a missing one.
    (" ", "", ""), ("", "\t", ""), ("", "", "\n"),
])
def test_an_unknown_input_fails_the_step(tmp_path, monkeypatch, inputs):
    assert run(tmp_path, monkeypatch, json.dumps([GOOD]), *inputs)[0] == 1
