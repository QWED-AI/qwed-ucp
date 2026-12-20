"""The QWED Verification Context document of a checkout's verification (#80)."""

import copy
import json
import math
from pathlib import Path

import jsonschema
import pytest
from hypothesis import given
from hypothesis import strategies as st

from qwed_ucp import UCPVerifier, __version__
from qwed_ucp.canonical import canonical_json
from qwed_ucp.core import GuardResult, UCPVerificationResult
from qwed_ucp.types import TrustStatus, aggregate_status
from qwed_ucp.verification_context import GUARDS
from tests.test_canonical_json import _document_proof_ref

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "qwed_verification" / "verification-context-1.0.schema.json")
    .read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)

CHECKOUT = {
    "ucp": {"version": "2026-08-25"},
    "currency": "USD",
    "tax_rate": 0.0825,
    "line_items": [{"id": "li-1", "quantity": 1, "item": {"id": "sku-1", "price": 10000}}],
    "totals": [
        {"type": "subtotal", "amount": 10000},
        {"type": "tax", "amount": 825},
        {"type": "total", "amount": 10825},
    ],
    "status": "ready_for_complete",
}


def _wrong_total():
    checkout = copy.deepcopy(CHECKOUT)
    checkout["totals"][2]["amount"] = 10826
    return checkout


def check_document(document):
    """Valid under the spec's schema, and its proof_ref resolves."""
    VALIDATOR.validate(document)
    proof_ref = document["context"]["evidence"]["proof_ref"]
    if document["verdict"] == "VERIFIED":
        assert proof_ref == _document_proof_ref(json.dumps(document))
    else:
        assert proof_ref is None
        assert document["context"]["decision"]["admission"] == "DENY"
    return document


def admission(document):
    return document["context"]["decision"]["admission"]


def test_verified_checkout_is_admitted():
    result = UCPVerifier().verify_checkout(CHECKOUT)
    document = check_document(result.to_verification_context())
    assert (document["verdict"], admission(document)) == ("VERIFIED", "ADMIT")
    assert document["spec_version"] == "1.0"
    assert document["context"]["proof"]["verifier"] == "qwed-ucp"
    assert document["context"]["proof"]["verifier_version"] == __version__
    assert document["context"]["proof"]["configuration"] == {
        "guards": ["Money Guard", "State Guard", "Structure Guard", "Line Items Guard"],
        "amount_format": "minor",
        "spec_version": "2026-08-25",
        "rounding_mode": "half_up",
    }
    assert document["context"]["interpretation"] == {"dialect": "UCP 2026-08-25, signed integer minor units"}
    evidence = document["context"]["evidence"]["evidence"]
    assert evidence["checkout_hash"] == result.checkout_hash
    assert evidence["status"] == "VERIFIED"
    assert [g["guard"] for g in evidence["guards"]] == list(GUARDS)


def test_proven_wrong_checkout_is_verified_and_denied():
    document = check_document(UCPVerifier().verify_checkout(_wrong_total()).to_verification_context())
    assert (document["verdict"], admission(document)) == ("VERIFIED", "DENY")
    assert document["context"]["evidence"]["evidence"]["status"] == "FAILED"


def test_no_error_text_or_checkout_value_is_copied():
    checkout = _wrong_total()
    checkout["currency"] = "USD"
    checkout["line_items"][0]["id"] = "SECRET-LINE-ID"
    text = json.dumps(UCPVerifier().verify_checkout(checkout).to_verification_context())
    assert "SECRET-LINE-ID" not in text
    assert "10826" not in text


def test_decimal_format():
    result = UCPVerifier(amount_format="decimal").verify_checkout({
        "currency": "USD",
        "line_items": [{"id": "li-1", "quantity": 1, "price": 100.0}],
        "totals": [{"type": "subtotal", "amount": 100.0}, {"type": "total", "amount": 100.0}],
        "status": "ready_for_complete",
    })
    document = check_document(result.to_verification_context())
    assert document["context"]["proof"]["configuration"]["spec_version"] is None
    assert "no UCP version" in document["object"]["formal_statement"]


def test_the_reading_context_is_bound():
    minor = UCPVerifier().verify_checkout(CHECKOUT).to_verification_context()
    other = UCPVerifier(rounding_mode="half_even").verify_checkout(CHECKOUT).to_verification_context()
    assert minor["object"]["formal_statement"] != other["object"]["formal_statement"]
    assert minor["context"]["evidence"]["proof_ref"] != other["context"]["evidence"]["proof_ref"]


def test_equal_json_values_hash_alike():
    as_floats = copy.deepcopy(CHECKOUT)
    for total in as_floats["totals"]:
        total["amount"] = float(total["amount"])
    a = UCPVerifier().verify_checkout(CHECKOUT)
    b = UCPVerifier().verify_checkout(as_floats)
    assert a.checkout_hash == b.checkout_hash
    assert a.status is b.status is TrustStatus.VERIFIED


@pytest.mark.parametrize("value", [math.nan, math.inf, 2**53 + 1, "\ud800"])
def test_checkout_without_canonical_encoding_is_blocked(value):
    checkout = copy.deepcopy(CHECKOUT)
    checkout["note"] = value
    result = UCPVerifier().verify_checkout(checkout)
    assert result.checkout_hash is None
    document = check_document(result.to_verification_context())
    assert (document["verdict"], admission(document)) == ("BLOCKED", "DENY")


def test_engine_error_is_blocked(monkeypatch):
    verifier = UCPVerifier()

    def boom(_checkout):
        raise RuntimeError("guard crashed")

    monkeypatch.setattr(verifier.money_guard, "verify", boom)
    result = verifier.verify_checkout(CHECKOUT)
    assert result.status is TrustStatus.ENGINE_ERROR
    document = check_document(result.to_verification_context())
    assert (document["verdict"], admission(document)) == ("BLOCKED", "DENY")
    assert "guard crashed" not in json.dumps(document)


# A result whose fields do not agree with each other, or that the verifier
# could not have recorded, is never admitted.
def _verified():
    return UCPVerifier().verify_checkout(CHECKOUT)


def _tamper_guard_failed(r):
    r.guards[1].status = TrustStatus.FAILED
    r.guards[1].verified = False


def _tamper_guard_renamed(r):
    r.guards[0].guard_name = "Money Guard "


def _tamper_guard_dropped(r):
    r.guards.pop()


def _tamper_guard_verified_flag(r):
    r.guards[0].verified = 1


def _tamper_failed_guard_verified_not_bool(r):
    # A FAILED guard whose verified flag is not the bool False.
    r.guards[1].status = TrustStatus.FAILED
    r.guards[1].verified = 0
    r.status = TrustStatus.FAILED
    r.verified = False


def _tamper_verified_flag(r):
    r.verified = False


def _tamper_context_version(r):
    r.context = dict(r.context, qwed_ucp_version="0.6.0")


def _tamper_context_extra_key(r):
    r.context = dict(r.context, extra=1)


def _tamper_context_unknown_format(r):
    r.context = dict(r.context, amount_format="MINOR")


def _tamper_context_not_dict(r):
    r.context = list(r.context.items())


def _tamper_hash_none(r):
    r.checkout_hash = None


def _tamper_hash_upper(r):
    r.checkout_hash = r.checkout_hash.upper().replace("SHA256", "sha256")


def _tamper_hash_short(r):
    r.checkout_hash = r.checkout_hash[:-1]


def _tamper_status_name(r):
    r.status = "VERIFIED"


@pytest.mark.parametrize("tamper", [
    _tamper_failed_guard_verified_not_bool, _tamper_guard_failed, _tamper_guard_renamed, _tamper_guard_dropped, _tamper_guard_verified_flag,
    _tamper_verified_flag, _tamper_context_version, _tamper_context_extra_key,
    _tamper_context_unknown_format, _tamper_context_not_dict, _tamper_hash_none, _tamper_hash_upper,
    _tamper_hash_short, _tamper_status_name,
])
def test_an_inconsistent_result_is_never_admitted(tamper):
    result = _verified()
    tamper(result)
    document = check_document(result.to_verification_context())
    assert admission(document) == "DENY"
    assert document["verdict"] == "BLOCKED"


def test_a_hand_built_result_is_blocked():
    document = check_document(UCPVerificationResult(verified=True).to_verification_context())
    assert (document["verdict"], admission(document)) == ("BLOCKED", "DENY")


@given(st.lists(st.sampled_from(list(TrustStatus)), min_size=4, max_size=4))
def test_every_status_maps_as_the_spec_requires(statuses):
    result = _verified()
    result.guards = [GuardResult(guard_name=name, status=s) for name, s in zip(GUARDS, statuses, strict=True)]
    result.status = aggregate_status(statuses)
    result.verified = result.status is TrustStatus.VERIFIED
    document = check_document(result.to_verification_context())
    expected = {
        TrustStatus.VERIFIED: ("VERIFIED", "ADMIT"),
        TrustStatus.FAILED: ("VERIFIED", "DENY"),
        TrustStatus.UNVERIFIABLE: ("UNVERIFIABLE", "DENY"),
        TrustStatus.UNSUPPORTED: ("UNVERIFIABLE", "DENY"),
        TrustStatus.PARTIAL: ("UNVERIFIABLE", "DENY"),
        TrustStatus.ENGINE_ERROR: ("BLOCKED", "DENY"),
        TrustStatus.QUARANTINED: ("BLOCKED", "DENY"),
    }[result.status]
    actual = (document["verdict"], admission(document))
    assert actual == expected


class _Anything:
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError(name)

    def __repr__(self):
        return "_Anything"


@pytest.mark.parametrize("result", [None, 1, "VERIFIED", {"verified": True}, _Anything()], ids=repr)
def test_never_raises(result):
    from qwed_ucp.verification_context import verification_context

    document = check_document(verification_context(result))
    assert (document["verdict"], admission(document)) == ("BLOCKED", "DENY")


# The cases the Express middleware's documents must agree on
# (middleware/express/test-context.js reads the same file).
PARITY = json.loads(
    (Path(__file__).parent / "fixtures" / "verification_context_parity.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", PARITY["cases"], ids=lambda c: c["name"])
def test_parity_cases(case):
    result = UCPVerifier(**case["options"]).verify_checkout(case["checkout"])
    document = check_document(result.to_verification_context())
    expected = case["expected"]
    assert result.checkout_hash == expected["checkout_hash"]
    assert result.status.name == expected["status"]
    assert document["verdict"] == expected["verdict"]
    assert admission(document) == expected["admission"]
    assert document["object"]["formal_statement"] == expected["formal_statement"]
    assert document["context"]["interpretation"] == expected["interpretation"]
    assert document["context"]["proof"]["outcome_treatment"] == expected["outcome_treatment"]
    assert [{"guard": g.guard_name, "status": g.status.name} for g in result.guards] == expected["guards"]
    # The whole document, proof_ref included, as the Express middleware writes it.
    assert document == expected["document"]
    assert canonical_json(document) == canonical_json(expected["document"])


def test_parity_cases_cover_each_guard_deciding_alone():
    """Every guard is the only one to refuse some shared case, so a guard
    verdict that differs between the two implementations shows."""
    alone = set()
    for case in PARITY["cases"]:
        refused = [g["guard"] for g in case["expected"]["guards"] if g["status"] != "VERIFIED"]
        if len(refused) == 1:
            alone.add(refused[0])
    assert alone == set(GUARDS)


def test_express_documents_are_valid_and_agree(tmp_path):
    """The Express middleware's documents for the shared cases, checked
    against the spec's schema here (Node has no schema validator in the
    package's dependencies)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    express = Path(__file__).parent.parent / "middleware" / "express"
    out = tmp_path / "documents.json"
    env = dict(__import__("os").environ, QWED_UCP_EMIT_DOCUMENTS=str(out))
    subprocess.run([node, "--test-name-pattern", "emit the documents", "test-context.js"],
                   cwd=express, env=env, check=True, capture_output=True)
    documents = json.loads(out.read_text(encoding="utf-8"))
    assert len(documents) == len(PARITY["cases"])
    for case, document in zip(PARITY["cases"], documents, strict=True):
        check_document(document)
        python = UCPVerifier(**case["options"]).verify_checkout(case["checkout"]).to_verification_context()
        # The same document, byte for byte once canonicalised, proof_ref included.
        assert canonical_json(document) == canonical_json(python), case["name"]
        assert document == python == case["expected"]["document"], case["name"]


# Adversarial variants of every value the admission reads (#80): a value
# that is not exactly what the verifier records is never admitted.
VALUE_VARIANTS = {
    "case": str.upper,
    "trailing space": lambda v: v + " ",
    "leading tab": lambda v: "\t" + v,
    "trailing newline": lambda v: v + "\n",
    "zero-width space": lambda v: v[:1] + "\u200b" + v[1:],
    "Cyrillic look-alike": lambda v: v.replace("a", "\u0430").replace("e", "\u0435").replace("o", "\u043e"),
    "fullwidth (NFKC folds it back)": lambda v: "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in v),
    "underscore for space": lambda v: v.replace(" ", "_").replace("-", "_"),
    "hyphen for underscore": lambda v: v.replace("_", "-"),
    "glued": lambda v: v.replace(" ", "").replace("_", ""),
    "one character short": lambda v: v[:-1],
    "empty": lambda v: "",
}


def _admitted(mutate):
    result = _verified()
    mutate(result)
    document = check_document(result.to_verification_context())
    return admission(document) == "ADMIT"


@pytest.mark.parametrize("variant", VALUE_VARIANTS, ids=str)
@pytest.mark.parametrize("field", ["amount_format", "spec_version", "rounding_mode", "qwed_ucp_version"])
def test_context_value_variants_are_not_admitted(field, variant):
    def mutate(r):
        changed = VALUE_VARIANTS[variant](r.context[field])
        assume_changed(changed, r.context[field])
        r.context = dict(r.context, **{field: changed})

    assert not _admitted(mutate)


@pytest.mark.parametrize("variant", VALUE_VARIANTS, ids=str)
@pytest.mark.parametrize("index", range(4))
def test_guard_name_variants_are_not_admitted(index, variant):
    def mutate(r):
        changed = VALUE_VARIANTS[variant](r.guards[index].guard_name)
        assume_changed(changed, r.guards[index].guard_name)
        r.guards[index].guard_name = changed

    assert not _admitted(mutate)


@pytest.mark.parametrize("variant", VALUE_VARIANTS, ids=str)
def test_checkout_hash_variants_are_not_admitted(variant):
    def mutate(r):
        changed = VALUE_VARIANTS[variant](r.checkout_hash)
        assume_changed(changed, r.checkout_hash)
        r.checkout_hash = changed

    assert not _admitted(mutate)


@pytest.mark.parametrize("length", [0, 70, 72])
def test_checkout_hash_lengths(length):
    def mutate(r):
        r.checkout_hash = ("sha256:" + "a" * 64 + "aaa")[:length]

    assert not _admitted(mutate)


def assume_changed(changed, original):
    if changed == original:
        pytest.skip("the variant leaves this value unchanged")


@given(st.sampled_from(["amount_format", "spec_version", "rounding_mode", "qwed_ucp_version"]), st.text())
def test_any_other_context_text_is_not_admitted(field, text):
    original = _verified().context[field]
    admitted = _admitted(lambda r: r.context.__setitem__(field, text))
    assert admitted is (text == original)


@given(st.text(min_size=71, max_size=71))
def test_any_other_hash_text_is_not_admitted(text):
    result = _verified()
    result.checkout_hash = text
    admitted = admission(result.to_verification_context()) == "ADMIT"
    # Any well-formed hash is the verifier's word for its checkout; only the
    # form is checked here, the binding to a checkout is the caller's.
    well_formed = text.startswith("sha256:") and all(c in "0123456789abcdef" for c in text[7:])
    assert admitted is well_formed


@pytest.mark.parametrize("value", [True, 1, 1.0, "True", "true", None])
def test_verified_must_be_exactly_true(value):
    def mutate(r):
        r.verified = value

    assert _admitted(mutate) is (value is True)
