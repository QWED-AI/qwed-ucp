"""The canonical JSON encoding against qwed-verification's shared vectors (#80).

The vectors in tests/fixtures/qwed_verification are copies of
qwed-verification's sdk-fixtures (see the README there); the QWED server and
SDKs read the same files.
"""

import hashlib
import json
import math
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from qwed_ucp.canonical import CanonicalJsonError, canonical_json, read_json_text, sha256_ref

FIXTURES = Path(__file__).parent / "fixtures" / "qwed_verification"
ENCODING = json.loads((FIXTURES / "canonical-json.json").read_text(encoding="utf-8"))
DOCUMENTS = json.loads((FIXTURES / "verification-context.json").read_text(encoding="utf-8"))


def _text(vector):
    if "json" in vector:
        return vector["json"]
    return "".join(part * times for part, times in vector["json_parts"])


@pytest.mark.parametrize("vector", ENCODING["encodes"], ids=lambda v: v["name"])
def test_encodes(vector):
    canonical = canonical_json(read_json_text(_text(vector)))
    assert canonical == vector["canonical"]
    assert "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest() == vector["proof_ref"]


@pytest.mark.parametrize("vector", ENCODING["refuses"], ids=lambda v: v["name"])
def test_refuses(vector):
    # Refused while reading the text or while encoding what was read: either
    # stage may be the one that refuses.
    assert _refused(_text(vector))


def _refused(text):
    try:
        value = read_json_text(text)
    except ValueError:
        return True
    try:
        canonical_json(value)
    except ValueError:
        return True
    return False


def _document_proof_ref(text):
    """The proof_ref a document binds (spec v1.0 section 3.3), or the refusal."""
    try:
        document = read_json_text(text)
    except ValueError:
        return None
    if type(document) is not dict:
        return None
    obj, context = document.get("object"), document.get("context")
    if type(obj) is not dict or type(context) is not dict or type(context.get("evidence")) is not dict:
        return None
    if "formal_statement" not in obj:
        return None
    bound_context = dict(context)
    bound_context["evidence"] = {k: v for k, v in context["evidence"].items() if k != "proof_ref"}
    try:
        return sha256_ref({"formal_statement": obj["formal_statement"], "context": bound_context})
    except ValueError:
        return None


@pytest.mark.parametrize("vector", DOCUMENTS["documents"], ids=lambda v: v["name"])
def test_document_proof_ref(vector):
    computed = _document_proof_ref(_text(vector))
    expected = vector["proof_ref"]
    if "refused" in expected:
        assert computed is None
    else:
        assert computed == expected["value"]


json_values = st.recursive(
    st.none() | st.booleans() | st.text()
    | st.integers(min_value=-(2**53), max_value=2**53)
    # A whole double from 2**53 up encodes as digits no double need hold
    # exactly once read as an integer (the vectors' "canonical text is not
    # always input"), so the read-back property is for floats below it.
    | st.floats(min_value=-(2.0**53), max_value=2.0**53),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(), inner, max_size=4),
    max_leaves=20,
)


@given(json_values)
def test_canonical_text_reads_back_to_the_same_encoding(value):
    canonical = canonical_json(value)
    assert canonical_json(read_json_text(canonical)) == canonical


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_numbers_read_back_to_the_same_double(value):
    assert float(canonical_json(value)) == value


@pytest.mark.parametrize("value", [
    math.nan, math.inf, -math.inf, 2**53 + 1, 10**400, "\ud800", {1: "a"}, {"a": "\udfff"},
    (1, 2), b"x", object(),
])
def test_refuses_what_the_encoding_cannot_hold(value):
    with pytest.raises(CanonicalJsonError):
        canonical_json(value)


def test_refuses_subclasses_of_json_types():
    class Str(str):
        pass

    class Dict(dict):
        pass

    class Int(int):
        pass

    for value in (Str("a"), Dict(a=1), Int(1), [Str("a")]):
        with pytest.raises(CanonicalJsonError):
            canonical_json(value)


def test_refuses_deep_nesting_without_recursion_error():
    value = []
    for _ in range(200):
        value = [value]
    with pytest.raises(CanonicalJsonError):
        canonical_json(value)


@pytest.mark.skipif(not hasattr(sys, "set_int_max_str_digits"), reason="no int_max_str_digits")
def test_an_integer_longer_than_python_reads_is_refused():
    """More digits than int_max_str_digits: json's int() raises ValueError,
    refused as an inexact integer rather than leaking that error."""
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(1000)
    try:
        with pytest.raises(CanonicalJsonError):
            read_json_text("1" * 1500)
    finally:
        sys.set_int_max_str_digits(before)


def test_a_value_that_holds_itself_twice_is_refused_promptly():
    """The checkout bound refuses at the depth limit instead of walking all
    2**64 paths of a list that holds itself twice. Run in a child process
    with a deadline, so a regression fails this test instead of hanging the
    suite."""
    import os
    import subprocess

    script = """
from qwed_ucp.canonical import CanonicalJsonError, checkout_ref
looped = []
looped += [looped, looped]
looped_dict = {}
looped_dict.update(a=looped_dict, b=looped_dict)
for value in (looped, looped_dict, {"note": looped}):
    try:
        checkout_ref(value)
    except CanonicalJsonError:
        continue
    raise SystemExit("not refused")
"""
    src = str(Path(__file__).parent.parent / "src")
    try:
        done = subprocess.run([sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": src},
                              capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        pytest.fail("checkout_ref did not refuse a self-referencing value within 30 seconds")
    assert done.returncode == 0, done.stderr or done.stdout
