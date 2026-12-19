"""The legacy Commerce Controller cannot pass a checkout (#87).

qwed_ucp.verifier.UCPVerifier skipped its money check without grand_total and
its state check without status or without intent, and returned verified: True
for a checkout with neither check run. Importing it raises, and its
two helper modules are gone.
"""

import importlib
import sys

import pytest

import qwed_ucp
from qwed_ucp.core import UCPVerifier


def _fresh_import(name):
    sys.modules.pop(name, None)
    return importlib.import_module(name)


def test_importing_the_legacy_verifier_raises_and_names_the_replacement():
    with pytest.raises(ImportError, match=r"qwed_ucp\.UCPVerifier"):
        _fresh_import("qwed_ucp.verifier")
    with pytest.raises(ImportError):
        from qwed_ucp.verifier import UCPVerifier  # noqa: F401


@pytest.mark.parametrize("name", ["qwed_ucp.guards.money_guard", "qwed_ucp.guards.state_guard"])
def test_the_legacy_helpers_are_gone(name):
    with pytest.raises(ModuleNotFoundError):
        _fresh_import(name)


def test_the_exported_verifier_is_the_core_one_and_fails_closed():
    assert qwed_ucp.UCPVerifier is UCPVerifier
    # The checkout the legacy verifier passed: {} and a total of 999999 on 1624 of goods.
    assert UCPVerifier().verify_checkout({}).verified is False
    checkout = {
        "ucp": {"version": "2026-08-25"}, "currency": "USD", "status": "incomplete",
        "line_items": [{"id": "li_1", "item": {"id": "v", "price": 1624}, "quantity": 1}],
        "totals": [{"type": "subtotal", "amount": 1624}, {"type": "total", "amount": 999999}],
    }
    assert UCPVerifier().verify_checkout(checkout).verified is False
