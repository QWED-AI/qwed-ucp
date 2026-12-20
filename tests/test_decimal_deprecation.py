"""The decimal amount format is deprecated since 0.8.0 (to be removed in
1.0.0): asking for it warns, naming the integrator's own line, and changes
no verdict."""

import warnings

import pytest

from qwed_ucp import AttestationGuard, ReadingContext, UCPVerifier
from qwed_ucp.context import DECIMAL_DEPRECATION
from qwed_ucp.guards.line_items import LineItemsGuard
from qwed_ucp.guards.money import MoneyGuard
from qwed_ucp.guards.schema import SchemaGuard
from qwed_ucp.guards.state import StateGuard
from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware

DECIMAL_CHECKOUT = {
    "currency": "USD",
    "line_items": [{"id": "li_1", "quantity": 1, "price": 100.0}],
    "totals": [{"type": "subtotal", "amount": 100.0}, {"type": "total", "amount": 100.0}],
    "status": "ready_for_complete",
}

ASKS_FOR_DECIMAL = {
    "UCPVerifier": lambda: UCPVerifier(amount_format="decimal"),
    "ReadingContext": lambda: ReadingContext(amount_format="decimal"),
    "MoneyGuard": lambda: MoneyGuard(amount_format="decimal"),
    "StateGuard": lambda: StateGuard(amount_format="decimal"),
    "LineItemsGuard": lambda: LineItemsGuard(amount_format="decimal"),
    "SchemaGuard": lambda: SchemaGuard(amount_format="decimal"),
    "AttestationGuard": lambda: AttestationGuard(secret_key="k" * 32, amount_format="decimal"),
    "UCPVerifier(context=)": lambda: UCPVerifier(context=ReadingContext(amount_format="decimal")),
}


@pytest.mark.parametrize("name", sorted(ASKS_FOR_DECIMAL))
def test_asking_for_the_decimal_format_warns_at_the_integrator_s_line(name):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ASKS_FOR_DECIMAL[name]()
    deprecations = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert deprecations, name
    assert all(str(w.message) == DECIMAL_DEPRECATION for w in deprecations)
    # The line that asked, in this file: never a line inside qwed_ucp.
    assert {w.filename for w in deprecations} == {__file__}, [w.filename for w in deprecations]


def test_one_verifier_warns_once_not_once_per_guard():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        UCPVerifier(amount_format="decimal")
    assert len([w for w in caught if issubclass(w.category, DeprecationWarning)]) == 1


def test_the_fastapi_middleware_warns_when_told_to_read_decimals():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        QWEDUCPMiddleware(app=None, amount_format="decimal")
    assert any(str(w.message) == DECIMAL_DEPRECATION for w in caught)


def test_add_middleware_warns_when_starlette_builds_it():
    # Starlette builds the middleware on the first request, after
    # add_middleware has returned: the warning comes then, and names
    # FastAPI's or Starlette's line, never one inside qwed_ucp.
    import os

    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    import qwed_ucp

    app = fastapi.FastAPI()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        app.add_middleware(QWEDUCPMiddleware, amount_format="decimal")
        TestClient(app).get("/")
    ours = [w for w in caught if str(w.message) == DECIMAL_DEPRECATION]
    assert len(ours) == 1
    assert not os.path.abspath(ours[0].filename).startswith(os.path.dirname(qwed_ucp.__file__) + os.sep)


@pytest.mark.parametrize("make", [
    lambda: UCPVerifier(), lambda: UCPVerifier(amount_format="minor"), lambda: ReadingContext(),
    lambda: MoneyGuard(), lambda: AttestationGuard(secret_key="k" * 32),
])
def test_the_minor_format_does_not_warn(make):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        make()
    assert [str(w.message) for w in caught] == []


def test_the_warning_changes_no_verdict():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        with pytest.raises(DeprecationWarning):
            UCPVerifier(amount_format="decimal")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        verifier = UCPVerifier(amount_format="decimal")
    right = verifier.verify_checkout(DECIMAL_CHECKOUT)
    assert right.context["amount_format"] == "decimal"
    assert right.status.name == "VERIFIED"
    wrong = {**DECIMAL_CHECKOUT, "totals": [{"type": "subtotal", "amount": 100.0}, {"type": "total", "amount": 99.0}]}
    assert verifier.verify_checkout(wrong).status.name == "FAILED"


def test_a_decimal_result_s_document_does_not_warn_again():
    # The integrator asked once, when building the verifier; qwed_ucp
    # rebuilding the recorded context for each document must not warn again.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        result = UCPVerifier(amount_format="decimal").verify_checkout(DECIMAL_CHECKOUT)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        document = result.to_verification_context()
    assert document["context"]["decision"]["admission"] == "ADMIT"


def test_silencing_a_rebuild_does_not_silence_another_thread():
    import threading

    from qwed_ucp.context import _REBUILDING

    seen = []

    def ask():
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            ReadingContext(amount_format="decimal")
        seen.append(len(caught))

    token = _REBUILDING.set(True)
    try:
        worker = threading.Thread(target=ask)
        worker.start()
        worker.join()
    finally:
        _REBUILDING.reset(token)
    assert seen == [1]


class _OwnInit(ReadingContext):
    """A subclass with an __init__ of its own: its frame is the integrator's."""

    def __init__(self):
        super().__init__(amount_format="decimal")  # the line the warning must name


def test_a_subclass_s_own_init_is_the_integrator_s_line():
    import inspect

    lines, start = inspect.getsourcelines(_OwnInit.__init__)
    expected = start + next(i for i, line in enumerate(lines) if "super().__init__" in line)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _OwnInit()
    (warning,) = [w for w in caught if str(w.message) == DECIMAL_DEPRECATION]
    assert (warning.filename, warning.lineno) == (__file__, expected)
