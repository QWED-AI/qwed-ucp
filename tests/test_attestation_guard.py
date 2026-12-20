"""Tests for Attestation Guard replay/context hardening."""

import copy
import secrets
import threading
import time
import uuid

import jwt
import pytest

from qwed_ucp.canonical import sha256_ref
from qwed_ucp.core import UCPVerificationResult, UCPVerifier
from qwed_ucp.guards.attestation import (
    AttestationGuard,
    ConsumedAttestationRegistry,
    ConsumedAttestationRegistryFull,
    InMemoryConsumedAttestationRegistry,
)
from qwed_ucp.types import TrustStatus

# Made per test run: no key material is stored in the repository.
SECRET = secrets.token_hex(32)


def verified_checkout():
    """A checkout every UCPVerifier guard verifies."""
    return {
        "currency": "USD",
        "status": "incomplete",
        "tax_rate": 0.0825,
        "line_items": [{"id": "bouquet_roses", "quantity": 1, "price": 100.00}],
        "totals": [
            {"type": "subtotal", "amount": 100.00},
            {"type": "tax", "amount": 8.25},
            {"type": "total", "amount": 108.25},
        ],
    }


def failing_checkout(total=999999.00):
    """The verified checkout with a total that does not add up."""
    checkout = verified_checkout()
    checkout["totals"][-1]["amount"] = total
    return checkout


# The context a guard with amount_format="decimal" records in its tokens.
DECIMAL_CONTEXT = {
    "amount_format": "decimal",
    "spec_version": None,
    "rounding_mode": "half_up",
    "qwed_ucp_version": "0.7.1",
}


def forged_payload(**overrides):
    """A payload signed with the guard's own secret, as an older or other signer could."""
    now = int(time.time())
    payload = {
        "iss": "qwed-ucp-attestation/v3",
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + 3600,
        "checkout_hash": "sha256:" + "0" * 64,
        "transaction_attempt_id": "attempt-1",
        "request_nonce": "nonce-1",
        "verified": True,
        "status": "VERIFIED",
        "context": DECIMAL_CONTEXT,
        "verification_context": {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 64},
    }
    payload.update(overrides)
    return {k: v for k, v in payload.items() if v is not _DROP}


_DROP = object()


class TestAttestationGuard:
    """Attestation replay and binding tests."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal",
            secret_key=SECRET,
            allow_insecure=True,
        )
        # A checkout UCPVerifier verifies: the attestation signs only those.
        self.checkout = verified_checkout()
        self.verification_result = {
            "verified": True,
            "errors": [],
        }

    def test_sign_checkout_requires_attempt_and_nonce(self):
        """Attestations must be bound to explicit event context."""
        result = self.guard.sign_checkout(
            self.checkout,
            self.verification_result,
            guards_passed=["Money Guard"],
            transaction_attempt_id="",
            request_nonce="",
        )

        assert result.verified is False
        assert "transaction_attempt_id" in result.error

    def test_attestation_verifies_with_matching_context_once(self):
        """A valid attestation can be consumed once for its exact context."""
        signed = self.guard.sign_checkout(
            self.checkout,
            self.verification_result,
            guards_passed=["Money Guard", "State Guard", "Structure Guard"],
            transaction_attempt_id="attempt-123",
            request_nonce="nonce-abc",
            session_id="session-1",
            merchant_id="merchant-9",
        )

        assert signed.verified is True
        assert signed.details["attestation_id"]

        verified = self.guard.verify_attestation(
            signed.token,
            expected_transaction_attempt_id="attempt-123",
            expected_request_nonce="nonce-abc",
            expected_session_id="session-1",
            expected_merchant_id="merchant-9",
        )

        assert verified.verified is True
        assert verified.details["jti"] == signed.details["attestation_id"]

    def test_attestation_replay_is_rejected_after_consumption(self):
        """Consumed attestations must not be reusable."""
        signed = self.guard.sign_checkout(
            self.checkout,
            self.verification_result,
            transaction_attempt_id="attempt-123",
            request_nonce="nonce-abc",
        )

        first = self.guard.verify_attestation(
            signed.token,
            expected_transaction_attempt_id="attempt-123",
            expected_request_nonce="nonce-abc",
        )
        second = self.guard.verify_attestation(
            signed.token,
            expected_transaction_attempt_id="attempt-123",
            expected_request_nonce="nonce-abc",
        )

        assert first.verified is True
        assert second.verified is False
        assert "already been consumed" in second.error

    def test_attestation_context_mismatch_fails_closed(self):
        """Attempt/nonce mismatch must invalidate the attestation."""
        signed = self.guard.sign_checkout(
            self.checkout,
            self.verification_result,
            transaction_attempt_id="attempt-123",
            request_nonce="nonce-abc",
        )

        result = self.guard.verify_attestation(
            signed.token,
            expected_transaction_attempt_id="attempt-other",
            expected_request_nonce="nonce-abc",
            consume=False,
        )

        assert result.verified is False
        assert "binding mismatch" in result.error

    def test_create_receipt_links_attestation_and_audit_chain(self):
        """Receipts should carry attestation and continuity identifiers."""
        receipt = self.guard.create_receipt(
            self.checkout,
            self.verification_result,
            attestation_id="att-1",
            transaction_attempt_id="attempt-123",
            previous_receipt_id="receipt-older",
        )

        assert receipt["receipt_id"] == "QWED-ATT-1"
        assert receipt["attestation_id"] == "att-1"
        assert receipt["transaction_attempt_id"] == "attempt-123"
        assert receipt["previous_receipt_id"] == "receipt-older"


class TestAttestationSignsOnlyVerifiedCheckouts:
    """GHSA-qfqr-mpqv-rhrv and #41: the verdict is the guard's own."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)

    def sign(self, checkout, result, **kwargs):
        kwargs.setdefault("transaction_attempt_id", "attempt-1")
        kwargs.setdefault("request_nonce", "nonce-1")
        return self.guard.sign_checkout(checkout, result, **kwargs)

    def test_advisory_poc_failed_result_is_not_signed(self):
        """The advisory's proof of concept: a failed result gets no token."""
        failed = {"verified": False, "errors": ["Money guard: total mismatch"]}
        signed = self.sign({"currency": "USD"}, failed)
        assert signed.verified is False
        assert signed.token is None

    @pytest.mark.parametrize("total", [999999.00, 0.50, 0.00, -108.25, 108.24, 108.26])
    def test_failing_checkout_with_caller_marked_verified_is_not_signed(self, total):
        """#41: a caller's verified=True does not make a wrong total verify."""
        checkout = failing_checkout(total)
        for claimed in (
            {"verified": True, "errors": []},
            UCPVerificationResult(verified=True),
            UCPVerificationResult(status=TrustStatus.VERIFIED),
        ):
            signed = self.sign(checkout, claimed)
            assert signed.verified is False, (total, claimed)
            assert signed.token is None
            assert "did not verify" in signed.error

    @pytest.mark.parametrize(
        "checkout",
        [{}, {"currency": "USD"}, None, [], "checkout", {"totals": []}],
        ids=["empty", "currency-only", "none", "list", "string", "no-totals"],
    )
    def test_checkout_that_cannot_verify_is_not_signed(self, checkout):
        signed = self.sign(checkout, {"verified": True})
        assert signed.verified is False
        assert signed.token is None

    @pytest.mark.parametrize(
        "claimed",
        [
            {"verified": False},
            {"verified": "true"},
            {"verified": "True"},
            {"verified": 1},
            {"verified": [True]},
            {},
            {"errors": []},
            UCPVerificationResult(verified=False),
            UCPVerificationResult(status=TrustStatus.PARTIAL),
            UCPVerificationResult(status=TrustStatus.UNVERIFIABLE),
            "verified",
            True,
        ],
        ids=[
            "false", "str-true", "str-True", "int-1", "list", "empty-dict",
            "no-verified-key", "result-false", "partial", "unverifiable", "string", "bool",
        ],
    )
    def test_result_not_marked_verified_stops_signing(self, claimed):
        """A verified checkout is still not signed when the caller's result says otherwise."""
        signed = self.sign(verified_checkout(), claimed)
        assert signed.verified is False
        assert signed.token is None

    def test_verified_checkout_signs_the_verifiers_guards(self):
        signed = self.sign(verified_checkout(), None, guards_passed=["Made-up Guard"])
        assert signed.verified is True
        payload = jwt.decode(signed.token, SECRET, algorithms=["HS256"])
        assert payload["verified"] is True
        assert payload["status"] == "VERIFIED"
        assert payload["guards_passed"] == ["Money Guard", "State Guard", "Structure Guard", "Line Items Guard"]
        assert payload["errors"] == []

    def test_verifier_failure_is_not_signed(self):
        class RaisingVerifier:
            def verify_checkout(self, checkout):
                raise RuntimeError("engine down")

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=RaisingVerifier())
        signed = guard.sign_checkout(
            verified_checkout(), {"verified": True},
            transaction_attempt_id="attempt-1", request_nonce="nonce-1",
        )
        assert signed.verified is False
        assert signed.token is None

    def test_checkout_changed_after_verification_is_judged_as_signed(self):
        """The guard verifies the checkout it hashes, not an earlier copy."""
        checkout = verified_checkout()
        result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
        assert result.verified is True
        tampered = copy.deepcopy(checkout)
        tampered["totals"][-1]["amount"] = 1.00
        signed = self.sign(tampered, result)
        assert signed.verified is False
        assert signed.token is None


    @pytest.mark.parametrize("swap_on", ["getitem", "get"])
    def test_checkout_whose_reads_disagree_with_its_contents_is_judged_on_its_contents(self, swap_on):
        """A dict subclass that shows the verifier good totals while it holds a wrong
        total must not get a token hashing the wrong total."""
        good_totals = verified_checkout()["totals"]

        class TwoFaced(dict):
            def __getitem__(self, key):
                if swap_on == "getitem" and key == "totals":
                    return good_totals
                return super().__getitem__(key)

            def get(self, key, default=None):
                if swap_on == "get" and key == "totals":
                    return good_totals
                return super().get(key, default)

        signed = self.sign(TwoFaced(failing_checkout()), None)
        assert signed.verified is False
        assert signed.token is None

    @pytest.mark.parametrize("amount", [float("nan"), float("inf"), float("-inf")], ids=["nan", "inf", "-inf"])
    def test_non_finite_amount_is_not_signed(self, amount):
        checkout = verified_checkout()
        checkout["totals"][-1]["amount"] = amount
        signed = self.sign(checkout, None)
        assert signed.verified is False
        assert signed.token is None

    def test_checkout_hash_is_the_canonical_json_hash(self):
        """The token's checkout_hash is the one a Verification Context names (#80)."""
        checkout = verified_checkout()
        signed = self.sign(checkout, None)
        assert signed.details["checkout_hash"] == sha256_ref(checkout)


class TestVerifyAttestationReadsTheVerdict:
    """GHSA-qfqr-mpqv-rhrv: a valid signature is not a verified checkout."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)

    def check(self, token, consume=False):
        return self.guard.verify_attestation(
            token,
            expected_transaction_attempt_id="attempt-1",
            expected_request_nonce="nonce-1",
            consume=consume,
        )

    def test_valid_verified_token_verifies(self):
        token = jwt.encode(forged_payload(), SECRET, algorithm="HS256")
        assert self.check(token).verified is True

    @pytest.mark.parametrize(
        "verified",
        [False, None, "true", "True", 1, 1.0, [True], {"v": True}, _DROP],
        ids=["false", "null", "str-true", "str-True", "int-1", "float-1", "list", "object", "missing"],
    )
    def test_token_whose_verified_claim_is_not_true_is_refused(self, verified):
        token = jwt.encode(forged_payload(verified=verified), SECRET, algorithm="HS256")
        result = self.check(token)
        assert result.verified is False
        assert "does not attest a verified checkout" in result.error

    @pytest.mark.parametrize(
        "status",
        ["FAILED", "PARTIAL", "verified", "Verified", " VERIFIED", "VERIFIED\n", "", None, 1],
    )
    def test_token_whose_status_is_not_verified_is_refused(self, status):
        token = jwt.encode(forged_payload(status=status), SECRET, algorithm="HS256")
        assert self.check(token).verified is False

    def test_token_without_status_is_refused(self):
        """Tokens from before 0.4.0 (no status claim) could attest a failed
        checkout, so they are refused even with verified=true."""
        token = jwt.encode(forged_payload(status=_DROP), SECRET, algorithm="HS256")
        result = self.check(token)
        assert result.verified is False
        assert "does not attest a verified checkout" in result.error

    @pytest.mark.parametrize("claim", ["iss", "exp", "iat", "jti"])
    def test_token_missing_a_required_claim_is_refused(self, claim):
        token = jwt.encode(forged_payload(**{claim: _DROP}), SECRET, algorithm="HS256")
        assert self.check(token).verified is False

    @pytest.mark.parametrize("iss", ["qwed-attestation-service", "qwed-ucp-attestation", "qwed-ucp-attestation/v2 ", "qwed-ucp-attestation/v2", "qwed-ucp-attestation/v3 ",
                                 "", "QWED-UCP-ATTESTATION/V2", "qwed-ucp-attestation/v1"])
    def test_token_from_another_issuer_is_refused(self, iss):
        token = jwt.encode(forged_payload(iss=iss), SECRET, algorithm="HS256")
        assert self.check(token).verified is False

    def test_token_signed_with_another_key_is_refused(self):
        token = jwt.encode(forged_payload(), secrets.token_hex(32), algorithm="HS256")
        assert self.check(token).verified is False

    def test_expired_token_is_refused(self):
        token = jwt.encode(forged_payload(exp=int(time.time()) - 10), SECRET, algorithm="HS256")
        assert self.check(token).verified is False


    def test_refused_token_is_not_consumed(self):
        """Refusing a failed verdict leaves the replay registry unchanged."""
        payload = forged_payload(verified=False)
        token = jwt.encode(payload, SECRET, algorithm="HS256")
        self.check(token, consume=True)
        assert self.guard._consumed_registry.is_consumed(payload["jti"]) is False

    def test_advisory_poc_end_to_end(self):
        """The advisory's flow no longer yields verified=True anywhere."""
        failed = {"verified": False, "errors": ["Money guard: total mismatch"]}
        signed = self.guard.sign_checkout(
            {"currency": "USD"}, failed,
            transaction_attempt_id="attempt-1", request_nonce="nonce-1",
        )
        assert (signed.verified, signed.token) == (False, None)


class TestVerifyAttestationBindsTheCheckout:
    """expected_checkout: the token must hash the checkout the receiver acts on."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        self.checkout = verified_checkout()
        self.signed = self.guard.sign_checkout(
            self.checkout, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1"
        )
        assert self.signed.verified is True

    def check(self, expected_checkout, consume=True):
        return self.guard.verify_attestation(
            self.signed.token,
            expected_transaction_attempt_id="attempt-1",
            expected_request_nonce="nonce-1",
            expected_checkout=expected_checkout,
            consume=consume,
        )

    def test_same_checkout_verifies(self):
        assert self.check(verified_checkout()).verified is True

    def test_same_checkout_with_other_key_order_verifies(self):
        reordered = dict(reversed(list(verified_checkout().items())))
        assert self.check(reordered).verified is True

    @pytest.mark.parametrize(
        "change",
        [
            lambda c: c["totals"][-1].update(amount=1.00),
            lambda c: c.update(currency="EUR"),
            lambda c: c["line_items"].append({"id": "extra", "quantity": 1, "price": 0}),
            lambda c: c.update(status="completed"),
            lambda c: c["totals"][-1].update(amount=108.250001),
        ],
        ids=["total", "currency", "extra-line", "status", "tiny-total"],
    )
    def test_other_checkout_is_refused_and_not_consumed(self, change):
        other = verified_checkout()
        change(other)
        result = self.check(other)
        assert result.verified is False
        assert "checkout binding mismatch" in result.error
        assert self.check(verified_checkout()).verified is True

    def test_expected_checkout_that_is_not_plain_json_is_refused(self):
        class Lying(dict):
            def items(self):
                return verified_checkout().items()

        assert self.check(Lying(failing_checkout()), consume=False).verified is False


class TestSnapshotIsWhatIsVerifiedAndSigned:
    """The verifier sees, and the token hashes, one plain-JSON snapshot."""

    def guard_with(self, verifier):
        return AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=verifier)

    def sign(self, guard, checkout, result=None):
        return guard.sign_checkout(
            checkout, result, transaction_attempt_id="attempt-1", request_nonce="nonce-1"
        )

    def test_token_hashes_exactly_what_the_verifier_saw(self):
        seen = []

        class Spy:
            def verify_checkout(self, checkout):
                seen.append(copy.deepcopy(checkout))
                return UCPVerifier(amount_format="decimal").verify_checkout(checkout)

        signed = self.sign(self.guard_with(Spy()), verified_checkout())
        assert signed.verified is True
        assert signed.details["checkout_hash"] == sha256_ref(seen[0])

    def test_verifier_that_changes_its_input_changes_neither_the_checkout_nor_the_hash(self):
        """The verifier gets a copy: what it does to it reaches neither the caller's
        checkout nor the signed hash."""
        class Mutating:
            def verify_checkout(self, checkout):
                result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
                checkout["totals"][-1]["amount"] = 1.00
                return result

        checkout = verified_checkout()
        before = copy.deepcopy(checkout)
        signed = self.sign(self.guard_with(Mutating()), checkout)
        assert signed.verified is True
        assert checkout == before
        assert signed.details["checkout_hash"] == sha256_ref(before)

    @pytest.mark.parametrize("amount", [float("nan"), float("inf")], ids=["nan", "inf"])
    def test_non_finite_amount_is_refused_before_any_verifier(self, amount):
        """Even a verifier that accepts everything never sees a non-finite amount."""
        class AcceptAll:
            def verify_checkout(self, checkout):
                return UCPVerificationResult(status=TrustStatus.VERIFIED)

        checkout = verified_checkout()
        checkout["totals"][-1]["amount"] = amount
        signed = self.sign(self.guard_with(AcceptAll()), checkout)
        assert (signed.verified, signed.token) == (False, None)

    def test_verifier_result_must_be_verified_in_both_fields(self):
        class Inconsistent:
            status = TrustStatus.VERIFIED
            verified = False
            error = None
            guards = []

        class Verifier:
            def verify_checkout(self, checkout):
                return Inconsistent()

        signed = self.sign(self.guard_with(Verifier()), verified_checkout())
        assert (signed.verified, signed.token) == (False, None)

    def test_verifier_status_must_be_the_verified_member_itself(self):
        class LooksVerified:
            name = "VERIFIED"

            def __eq__(self, other):
                return True

            __hash__ = object.__hash__

        class Result:
            status = LooksVerified()
            verified = True
            error = None
            guards = []

        class Verifier:
            def verify_checkout(self, checkout):
                return Result()

        signed = self.sign(self.guard_with(Verifier()), verified_checkout())
        assert (signed.verified, signed.token) == (False, None)

    def test_lying_dict_items_is_refused(self):
        good = verified_checkout()

        class Lying(dict):
            def items(self):
                return good.items()

        signed = self.sign(AttestationGuard(amount_format="decimal", secret_key=SECRET), Lying(failing_checkout()))
        assert (signed.verified, signed.token) == (False, None)

    def test_lying_list_iter_is_refused(self):
        good_totals = verified_checkout()["totals"]

        class LyingList(list):
            def __iter__(self):
                return iter(good_totals)

        checkout = failing_checkout()
        checkout["totals"] = LyingList(checkout["totals"])
        signed = self.sign(AttestationGuard(amount_format="decimal", secret_key=SECRET), checkout)
        assert (signed.verified, signed.token) == (False, None)

    @pytest.mark.parametrize(
        "make",
        [
            lambda c: c.update(currency=type("S", (str,), {})("USD")),
            lambda c: c["totals"][-1].update(amount=type("F", (float,), {})(108.25)),
            lambda c: c["line_items"][0].update(quantity=type("I", (int,), {})(1)),
            lambda c: c.update(totals=tuple(c["totals"])),
            lambda c: c.update({1: "int-key"}),
        ],
        ids=["str-subclass", "float-subclass", "int-subclass", "tuple", "int-key"],
    )
    def test_values_that_are_not_plain_json_are_refused(self, make):
        checkout = verified_checkout()
        make(checkout)
        signed = self.sign(AttestationGuard(amount_format="decimal", secret_key=SECRET), checkout)
        assert (signed.verified, signed.token) == (False, None)


class TestCallerResultCanOnlyStopSigning:
    """A caller's result with a failing status stops signing, as an attribute or a key."""

    def sign(self, result):
        return AttestationGuard(amount_format="decimal", secret_key=SECRET).sign_checkout(
            verified_checkout(), result, transaction_attempt_id="attempt-1", request_nonce="nonce-1"
        )

    @pytest.mark.parametrize(
        "result",
        [
            {"verified": True, "status": "FAILED"},
            {"verified": True, "status": TrustStatus.FAILED},
            {"verified": True, "status": "verified"},
            {"verified": True, "status": None},
            type("R", (), {"verified": True, "status": TrustStatus.FAILED, "error": None})(),
            type("R", (), {"verified": True, "status": "VERIFIED", "error": None})(),
        ],
        ids=["dict-str-failed", "dict-enum-failed", "dict-lowercase", "dict-none", "obj-failed", "obj-str-status"],
    )
    def test_failing_status_stops_signing(self, result):
        signed = self.sign(result)
        assert (signed.verified, signed.token) == (False, None)

    @pytest.mark.parametrize(
        "result",
        [
            {"verified": True},
            {"verified": True, "status": "VERIFIED"},
            {"verified": True, "status": TrustStatus.VERIFIED},
            UCPVerificationResult(status=TrustStatus.VERIFIED),
            None,
        ],
        ids=["dict", "dict-str-verified", "dict-enum-verified", "result", "none"],
    )
    def test_verified_result_allows_signing(self, result):
        assert self.sign(result).verified is True


class TestReceiptVerdict:
    """create_receipt records the guard's verdict, not the caller's."""

    def receipt(self, checkout, result):
        return AttestationGuard(amount_format="decimal", secret_key=SECRET).create_receipt(
            checkout, result, attestation_id="att-1", transaction_attempt_id="attempt-1"
        )

    def test_failing_checkout_with_caller_verified_is_not_verified(self):
        receipt = self.receipt(failing_checkout(), {"verified": True, "errors": []})
        assert receipt["verified"] is False
        assert any("Total mismatch" in e for e in receipt["errors"])

    def test_verified_checkout_with_caller_failed_is_not_verified(self):
        receipt = self.receipt(verified_checkout(), {"verified": False, "errors": ["caller says no"]})
        assert receipt["verified"] is False
        assert "caller says no" in receipt["errors"]

    @pytest.mark.parametrize("checkout", [None, "x", {1: 2}], ids=["none", "string", "int-key"])
    def test_checkout_that_cannot_verify_is_not_verified(self, checkout):
        assert self.receipt(checkout, {"verified": True})["verified"] is False

    def test_unreadable_caller_result_is_recorded_not_hidden(self):
        class Unreadable:
            verified = True
            status = TrustStatus.VERIFIED

            @property
            def error(self):
                raise RuntimeError("boom")

        receipt = self.receipt(verified_checkout(), Unreadable())
        assert receipt["verified"] is False
        assert any("could not be read" in e for e in receipt["errors"])

    @pytest.mark.parametrize("result", [None, {"verified": True}], ids=["none", "dict"])
    def test_verified_checkout_is_verified(self, result):
        receipt = self.receipt(verified_checkout(), result)
        assert receipt["verified"] is True
        assert receipt["errors"] == []


class FakeClock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def fake_registry(**kwargs):
    """A registry on a fake wall clock and a fake monotonic clock, started together."""
    wall, mono = FakeClock(), FakeClock(5.0)
    return InMemoryConsumedAttestationRegistry(clock=wall, monotonic=mono, **kwargs), wall, mono


def advance(seconds, *clocks):
    for clock in clocks:
        clock.now += seconds


def run_together(count, action):
    """Run action() in count threads released at once; return their results."""
    barrier = threading.Barrier(count)
    results = [None] * count

    def worker(index):
        barrier.wait()
        results[index] = action()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


class TestInMemoryConsumedAttestationRegistry:
    """#41: the default registry forgets an id only once its token has expired, and is bounded."""

    def test_consumes_each_id_once(self):
        registry = InMemoryConsumedAttestationRegistry()
        assert registry.is_consumed("a") is False
        assert registry.consume("a", 2_000_000_000) is True
        assert registry.is_consumed("a") is True
        assert registry.consume("a", 2_000_000_000) is False

    @pytest.mark.parametrize(
        "other",
        ["A", "a ", " a", "a\n", "a\t", "a\u200b", "\u0430", "\uff41"],
        ids=["upper", "trailing-space", "leading-space", "newline", "tab", "zero-width", "cyrillic", "fullwidth"],
    )
    def test_ids_are_compared_exactly(self, other):
        """A jti is signed as it is: another string is another token's id,
        and consuming it leaves the first one consumed."""
        registry = InMemoryConsumedAttestationRegistry()
        assert registry.consume("a", 2_000_000_000) is True
        assert registry.consume(other, 2_000_000_000) is True
        assert registry.consume("a", 2_000_000_000) is False

    def test_id_is_kept_until_its_token_has_expired(self):
        registry, wall, mono = fake_registry()
        exp = int(wall.now) + 3600
        registry.consume("a", exp)
        start = wall.now
        for elapsed in (3599, 3600, 3659, 3660):
            advance(start + elapsed - wall.now, wall, mono)
            assert registry.is_consumed("a") is True, elapsed
            assert registry.consume("a", exp) is False, elapsed
        advance(1, wall, mono)  # exp + 61
        assert registry.is_consumed("a") is False
        assert len(registry) == 0

    def test_id_of_a_longer_token_is_kept_until_it_expires(self):
        registry, wall, mono = fake_registry()
        exp = int(wall.now) + 7200
        registry.consume("a", exp)
        advance(7260, wall, mono)
        assert registry.is_consumed("a") is True
        advance(1, wall, mono)
        assert registry.is_consumed("a") is False

    def test_id_is_kept_at_least_a_token_lifetime(self):
        """Even a token close to expiry keeps its id an hour: a wall clock
        stepped back by up to an hour cannot revive it."""
        registry, wall, mono = fake_registry()
        registry.consume("a", int(wall.now) + 10)
        advance(3660, mono)
        assert registry.is_consumed("a") is True
        advance(1, mono)
        assert registry.is_consumed("a") is False

    @pytest.mark.parametrize("left", [0, -1, -3600], ids=["at-exp", "just-after", "long-after"])
    def test_expired_token_is_refused_not_recorded(self, left):
        """A consume that runs after exp (a stall after decoding) is refused:
        its record could already be due to go, and a second one would pass."""
        registry, wall, _ = fake_registry()
        assert registry.consume("a", int(wall.now) + left) is False
        assert registry.is_consumed("a") is False
        assert len(registry) == 0

    def test_token_one_second_before_expiry_is_consumed(self):
        registry, wall, _ = fake_registry()
        assert registry.consume("a", int(wall.now) + 1) is True

    def test_wall_clock_jumping_forward_does_not_drop_ids(self):
        registry, wall, mono = fake_registry()
        exp = int(wall.now) + 3600
        registry.consume("a", exp)
        advance(10 * 3600, wall)  # wall clock jumps; monotonic time barely moves
        assert registry.is_consumed("a") is True
        advance(-10 * 3600, wall)  # and comes back: the token verifies again, the id is still there
        assert registry.consume("a", exp) is False

    def test_expired_ids_are_dropped_so_it_stays_bounded(self):
        registry, wall, mono = fake_registry()
        for i in range(1000):
            registry.consume(f"old-{i}", int(wall.now) + 10)
        registry.consume("new", int(wall.now) + 7200)
        assert len(registry) == 1001
        advance(3661, wall, mono)
        assert len(registry) == 1
        assert registry.is_consumed("new") is True

    def test_full_registry_refuses_rather_than_forgets(self):
        registry, wall, mono = fake_registry(max_entries=3)
        registry.consume("a", int(wall.now) + 10)
        registry.consume("b", int(wall.now) + 7200)
        assert registry.consume("c", int(wall.now) + 7200) is True  # exactly at the bound
        with pytest.raises(ConsumedAttestationRegistryFull):
            registry.consume("d", int(wall.now) + 7200)  # one over
        assert all(registry.is_consumed(i) for i in "abc")
        assert registry.is_consumed("d") is False
        advance(3661, wall, mono)  # "a" goes; there is room again
        assert registry.consume("d", int(wall.now) + 3600) is True
        assert registry.consume("b", int(wall.now) + 3600) is False

    def test_an_id_already_held_is_refused_as_consumed_even_when_full(self):
        registry = InMemoryConsumedAttestationRegistry(max_entries=1)
        registry.consume("a", 2_000_000_000)
        assert registry.consume("a", 2_000_000_000) is False

    @pytest.mark.parametrize("max_entries", [0, -1, True, 1.5, "10", None])
    def test_max_entries_must_be_a_positive_int(self, max_entries):
        with pytest.raises(ValueError):
            InMemoryConsumedAttestationRegistry(max_entries=max_entries)

    @pytest.mark.parametrize("attestation_id", ["", None, 1, b"a", ["a"], type("S", (str,), {})("a")])
    def test_id_must_be_a_non_empty_str(self, attestation_id):
        registry = InMemoryConsumedAttestationRegistry()
        with pytest.raises(ValueError):
            registry.consume(attestation_id, 2_000_000_000)
        with pytest.raises(ValueError):
            registry.is_consumed(attestation_id)

    @pytest.mark.parametrize("expires_at", ["2000000000", 2e9, True, None])
    def test_expiry_must_be_an_int(self, expires_at):
        with pytest.raises(ValueError):
            InMemoryConsumedAttestationRegistry().consume("a", expires_at)

    def test_concurrent_consumers_get_one_success(self):
        registry = InMemoryConsumedAttestationRegistry()
        results = run_together(32, lambda: registry.consume("a", 2_000_000_000))
        assert results.count(True) == 1
        assert results.count(False) == 31

    def test_is_a_consumed_attestation_registry(self):
        assert isinstance(InMemoryConsumedAttestationRegistry(), ConsumedAttestationRegistry)


class TestConsumeOnceAcrossGuards:
    """#41: a token consumed on one guard is refused on every guard sharing the registry."""

    def sign(self, guard):
        signed = guard.sign_checkout(
            verified_checkout(), None, transaction_attempt_id="attempt-1", request_nonce="nonce-1",
        )
        assert signed.verified is True
        return signed.token

    @staticmethod
    def check(guard, token, consume=True):
        return guard.verify_attestation(
            token,
            expected_transaction_attempt_id="attempt-1",
            expected_request_nonce="nonce-1",
            expected_checkout=verified_checkout(),
            consume=consume,
        )

    def test_token_consumed_on_one_guard_is_refused_on_another(self):
        """The issue's case: workers A and B share a secret and a registry."""
        registry = InMemoryConsumedAttestationRegistry()
        worker_a = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        worker_b = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        token = self.sign(worker_a)
        assert self.check(worker_a, token).verified is True
        replay = self.check(worker_b, token)
        assert replay.verified is False
        assert "already been consumed" in replay.error
        assert self.check(worker_b, token, consume=False).verified is False

    def test_check_without_consuming_leaves_the_token_for_one_use(self):
        registry = InMemoryConsumedAttestationRegistry()
        worker_a = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        worker_b = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        token = self.sign(worker_a)
        assert self.check(worker_a, token, consume=False).verified is True
        assert self.check(worker_b, token).verified is True
        assert self.check(worker_a, token).verified is False

    def test_guards_without_a_shared_registry_do_not_see_each_other(self):
        """Documented scope of the default: one registry per guard."""
        worker_a = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        worker_b = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        token = self.sign(worker_a)
        assert self.check(worker_a, token).verified is True
        assert self.check(worker_b, token).verified is True

    def test_registry_is_given_the_token_expiry(self):
        seen = []

        class Recording(InMemoryConsumedAttestationRegistry):
            def consume(self, attestation_id, expires_at):
                seen.append((attestation_id, expires_at))
                return super().consume(attestation_id, expires_at)

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=Recording())
        token = self.sign(guard)
        payload = jwt.decode(token, SECRET, algorithms=["HS256"], issuer="qwed-ucp-attestation/v3")
        assert self.check(guard, token).verified is True
        assert seen == [(payload["jti"], payload["exp"])]

    def test_consumed_id_outlives_the_token(self):
        """The record stays while the token can still verify."""
        mono = FakeClock()
        guard = AttestationGuard(amount_format="decimal",
            secret_key=SECRET, consumed_registry=InMemoryConsumedAttestationRegistry(monotonic=mono),
        )
        token = self.sign(guard)
        assert self.check(guard, token).verified is True
        mono.now += 3659
        assert self.check(guard, token).verified is False

    def test_consume_after_a_stall_past_expiry_is_refused(self):
        """The token decodes before exp, but consume runs after it: refused."""
        late = FakeClock(time.time() + 3600 + 61)
        guard = AttestationGuard(amount_format="decimal",
            secret_key=SECRET, consumed_registry=InMemoryConsumedAttestationRegistry(clock=late),
        )
        token = self.sign(guard)
        for _ in range(2):
            result = self.check(guard, token)
            assert result.verified is False
            assert "consumed or has expired" in result.error

    def test_full_registry_refuses_the_token(self):
        registry = InMemoryConsumedAttestationRegistry(max_entries=1)
        registry.consume("someone-else", int(time.time()) + 3600)
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        token = self.sign(guard)
        result = self.check(guard, token)
        assert result.verified is False
        assert "registry is full" in result.error
        assert self.check(guard, token, consume=False).verified is True  # not consumed, not lost

    def test_registry_error_refuses_the_token(self):
        class Down:
            def consume(self, attestation_id, expires_at):
                raise ConnectionError("store unreachable")

            def is_consumed(self, attestation_id):
                raise ConnectionError("store unreachable")

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=Down())
        token = self.sign(guard)
        for consume in (True, False):
            result = self.check(guard, token, consume=consume)
            assert result.verified is False
            assert "registry failed" in result.error

    @pytest.mark.parametrize("answer", [1, "yes", None, [True], object()], ids=["1", "str", "None", "list", "object"])
    def test_consume_answer_other_than_true_refuses(self, answer):
        class Loose:
            def consume(self, attestation_id, expires_at):
                return answer

            def is_consumed(self, attestation_id):
                return False

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=Loose())
        assert self.check(guard, self.sign(guard)).verified is False

    @pytest.mark.parametrize("answer", [0, "", None, [], "no"], ids=["0", "empty", "None", "list", "str"])
    def test_is_consumed_answer_other_than_false_refuses(self, answer):
        class Loose:
            def consume(self, attestation_id, expires_at):
                return True

            def is_consumed(self, attestation_id):
                return answer

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=Loose())
        assert self.check(guard, self.sign(guard), consume=False).verified is False

    @pytest.mark.parametrize("registry", [object(), set(), "redis://", type("Half", (), {"consume": lambda *a: True})()])
    def test_registry_without_the_two_methods_is_rejected(self, registry):
        with pytest.raises(TypeError):
            AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)

    @pytest.mark.parametrize("jti", [5, ["a"], {"a": 1}, "", True], ids=["int", "list", "object", "empty", "bool"])
    def test_token_with_a_non_string_jti_is_refused(self, jti):
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        token = jwt.encode(forged_payload(jti=jti), SECRET, algorithm="HS256")
        result = guard.verify_attestation(
            token, expected_transaction_attempt_id="attempt-1", expected_request_nonce="nonce-1",
        )
        assert result.verified is False

    def test_concurrent_verifications_of_one_token_get_one_success(self):
        registry = InMemoryConsumedAttestationRegistry()
        guards = [AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry) for _ in range(4)]
        token = self.sign(guards[0])
        results = run_together(32, lambda: [self.check(g, token).verified for g in guards])
        flat = [v for row in results for v in row]
        assert flat.count(True) == 1

    def test_refused_token_does_not_take_a_slot(self):
        registry = InMemoryConsumedAttestationRegistry(max_entries=1)
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, consumed_registry=registry)
        token = self.sign(guard)
        wrong = guard.verify_attestation(
            token, expected_transaction_attempt_id="attempt-other", expected_request_nonce="nonce-1",
        )
        assert wrong.verified is False
        assert len(registry) == 0
        assert self.check(guard, token).verified is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

class TestTokenNamesTheVerificationContext:
    """#80: the token and the receipt carry the verifier's Verification Context
    instead of the fixed labels engine and verification_mode."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)

    def sign(self, checkout, guard=None):
        return (guard or self.guard).sign_checkout(
            checkout, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1")

    def test_token_carries_the_documents_proof_ref(self):
        checkout = verified_checkout()
        signed = self.sign(checkout)
        payload = jwt.decode(signed.token, SECRET, algorithms=["HS256"], issuer="qwed-ucp-attestation/v3")
        document = UCPVerifier(amount_format="decimal").verify_checkout(checkout).to_verification_context()
        assert payload["verification_context"] == {
            "spec_version": "1.0",
            "proof_ref": document["context"]["evidence"]["proof_ref"],
        }
        assert document["context"]["evidence"]["evidence"]["checkout_hash"] == payload["checkout_hash"]
        assert "engine" not in payload
        assert "verification_mode" not in payload

    def test_receipt_carries_the_document(self):
        receipt = self.guard.create_receipt(
            verified_checkout(), None, attestation_id="a-1", transaction_attempt_id="attempt-1")
        assert receipt["verified"] is True
        assert receipt["verification_context"]["context"]["decision"]["admission"] == "ADMIT"
        assert "engine" not in receipt
        assert "verification_mode" not in receipt

    def test_receipt_of_a_failing_checkout_carries_a_denying_document(self):
        receipt = self.guard.create_receipt(
            failing_checkout(), None, attestation_id="a-1", transaction_attempt_id="attempt-1")
        assert receipt["verified"] is False
        document = receipt["verification_context"]
        assert (document["verdict"], document["context"]["decision"]["admission"]) == ("VERIFIED", "DENY")

    def test_a_verifier_whose_document_names_another_checkout_gets_nothing_signed(self):
        class OtherCheckout:
            def verify_checkout(self, checkout):
                result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
                result.checkout_hash = sha256_ref(failing_checkout())
                return result

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=OtherCheckout())
        signed = self.sign(verified_checkout(), guard)
        assert (signed.verified, signed.token) == (False, None)
        receipt = guard.create_receipt(
            verified_checkout(), None, attestation_id="a-1", transaction_attempt_id="attempt-1")
        assert receipt["verified"] is False

    def test_a_verifier_result_with_no_hash_gets_nothing_signed(self):
        class NoHash:
            def verify_checkout(self, checkout):
                result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
                result.checkout_hash = None
                return result

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=NoHash())
        assert self.sign(verified_checkout(), guard).token is None

    @pytest.mark.parametrize("value", [2**53 + 1, "\ud800"], ids=["inexact-int", "lone-surrogate"])
    def test_a_checkout_the_encoding_cannot_hold_is_not_signed(self, value):
        checkout = verified_checkout()
        checkout["note"] = value
        signed = self.sign(checkout)
        assert (signed.verified, signed.token) == (False, None)

    def test_equal_json_numbers_are_one_checkout(self):
        """100.0 and 100 are one JSON number, read alike by the guards; the
        token binds the value, as the Verification Context does."""
        checkout = verified_checkout()
        checkout["line_items"][0]["price"] = 100.0
        checkout["totals"][0]["amount"] = 100.0
        signed = self.sign(checkout)
        as_int = verified_checkout()
        as_int["line_items"][0]["price"] = 100
        as_int["totals"][0]["amount"] = 100
        assert UCPVerifier(amount_format="decimal").verify_checkout(as_int).verified
        result = self.guard.verify_attestation(
            signed.token, expected_transaction_attempt_id="attempt-1",
            expected_request_nonce="nonce-1", expected_checkout=as_int)
        assert result.verified is True

    def test_a_different_value_is_another_checkout(self):
        signed = self.sign(verified_checkout())
        other = verified_checkout()
        other["totals"][0]["amount"] = 100.000001
        result = self.guard.verify_attestation(
            signed.token, expected_transaction_attempt_id="attempt-1",
            expected_request_nonce="nonce-1", expected_checkout=other)
        assert result.verified is False


class TestCheckoutBindingVariants:
    """#80: the checkout a token binds, under variants of the checkout the
    receiver holds. One JSON value is one checkout; any other is refused."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        self.token = self.guard.sign_checkout(
            verified_checkout(), None, transaction_attempt_id="attempt-1", request_nonce="nonce-1").token
        assert self.token

    def accepts(self, checkout):
        return self.guard.verify_attestation(
            self.token, expected_transaction_attempt_id="attempt-1", expected_request_nonce="nonce-1",
            expected_checkout=checkout, consume=False).verified

    @staticmethod
    def changed(f):
        checkout = verified_checkout()
        f(checkout)
        return checkout

    def test_key_order_is_one_checkout(self):
        assert self.accepts(dict(reversed(list(verified_checkout().items()))))

    def test_negative_zero_is_zero(self):
        signed = verified_checkout()
        signed["discount"] = 0
        guard = self.guard
        token = guard.sign_checkout(signed, None, transaction_attempt_id="a", request_nonce="n").token
        other = verified_checkout()
        other["discount"] = -0.0
        assert guard.verify_attestation(token, expected_transaction_attempt_id="a", expected_request_nonce="n",
                                        expected_checkout=other, consume=False).verified

    @pytest.mark.parametrize("change", [
        lambda c: c.__setitem__("currency", "usd"),
        lambda c: c.__setitem__("currency", "USD "),
        lambda c: c.__setitem__("currency", "U\u200bSD"),
        lambda c: c.__setitem__("currency", "US\u0044\u0336"),
        lambda c: c.__setitem__("currency", "\u0055SD".replace("S", "\u0405")),
        lambda c: c.__setitem__("currency", "\uff35\uff33\uff24"),
        lambda c: c["line_items"][0].__setitem__("id", "bouquet-roses"),
        lambda c: c["line_items"][0].__setitem__("id", "bouquetroses"),
        lambda c: c["line_items"][0].__setitem__("id", "bouquet_roses\t"),
        lambda c: c["line_items"][0].__setitem__("id", "Bouquet_roses"),
        lambda c: c["totals"][0].__setitem__("amount", "100.00"),
        lambda c: c["totals"][0].__setitem__("amount", 100.00000000000001),
        lambda c: c.__setitem__("note", None),
        lambda c: c["line_items"].append(c["line_items"][0]),
        lambda c: c["totals"].reverse(),
        lambda c: c.__setitem__("caf\u00e9", 1),
    ], ids=["case", "space", "zero-width", "combining", "cyrillic", "fullwidth", "hyphen", "glued", "tab",
            "capital", "string-amount", "next-double", "explicit-null", "duplicate-line", "order", "new-key"])
    def test_any_other_value_is_refused(self, change):
        assert not self.accepts(self.changed(change))

    def test_nfc_and_nfd_are_two_checkouts(self):
        import unicodedata
        nfc = self.changed(lambda c: c["line_items"][0].__setitem__("id", unicodedata.normalize("NFC", "caf\u00e9")))
        nfd = self.changed(lambda c: c["line_items"][0].__setitem__("id", unicodedata.normalize("NFD", "caf\u00e9")))
        token = self.guard.sign_checkout(nfc, None, transaction_attempt_id="a", request_nonce="n").token
        accepts = lambda co: self.guard.verify_attestation(
            token, expected_transaction_attempt_id="a", expected_request_nonce="n",
            expected_checkout=co, consume=False).verified
        assert accepts(nfc)
        assert not accepts(nfd)

    @pytest.mark.parametrize("value", [2**53 + 1, "\ud800", float("nan")], ids=["inexact", "surrogate", "nan"])
    def test_a_checkout_the_encoding_cannot_hold_is_refused(self, value):
        assert not self.accepts(self.changed(lambda c: c.__setitem__("note", value)))


class TestReceiptDocumentAgreesWithTheReceipt:
    """A receipt never carries an ADMIT document when it is not verified."""

    def receipt(self, guard, checkout, result=None):
        return guard.create_receipt(checkout, result, attestation_id="a-1", transaction_attempt_id="attempt-1")

    def test_caller_marked_failed(self):
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        receipt = self.receipt(guard, verified_checkout(), {"verified": False, "errors": ["caller refused"]})
        assert receipt["verified"] is False
        assert receipt["verification_context"] is None

    def test_verifier_reading_another_context(self):
        class Wrapper:
            def verify_checkout(self, checkout):
                return UCPVerifier().verify_checkout(checkout)

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=Wrapper())
        receipt = self.receipt(guard, verified_checkout())
        assert receipt["verified"] is False
        assert receipt["verification_context"] is None

    def test_document_naming_another_checkout(self):
        class OtherCheckout:
            def verify_checkout(self, checkout):
                result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
                result.checkout_hash = sha256_ref(failing_checkout())
                return result

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=OtherCheckout())
        receipt = self.receipt(guard, verified_checkout())
        assert receipt["verified"] is False
        assert receipt["verification_context"] is None

    def test_verified_receipt_carries_its_admit_document(self):
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        receipt = self.receipt(guard, verified_checkout(), {"verified": True})
        assert receipt["verified"] is True
        assert receipt["verification_context"]["context"]["decision"]["admission"] == "ADMIT"


class TestTokenMustNameADocument:
    """A v3 token is accepted only with its verification_context claim."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)

    def check(self, **overrides):
        token = jwt.encode(forged_payload(**overrides), SECRET, algorithm="HS256")
        return self.guard.verify_attestation(
            token, expected_transaction_attempt_id="attempt-1", expected_request_nonce="nonce-1", consume=False)

    def test_the_well_formed_claim_is_accepted(self):
        assert self.check().verified is True

    @pytest.mark.parametrize("claim", [
        _DROP, None, {}, [], "sha256:" + "0" * 64,
        {"spec_version": "1.0"},
        {"proof_ref": "sha256:" + "0" * 64},
        {"spec_version": "1.0", "proof_ref": None},
        {"spec_version": "1.1", "proof_ref": "sha256:" + "0" * 64},
        {"spec_version": "1.0 ", "proof_ref": "sha256:" + "0" * 64},
        {"spec_version": 1.0, "proof_ref": "sha256:" + "0" * 64},
        {"spec_version": "1.0", "proof_ref": "SHA256:" + "0" * 64},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "A" * 64},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 63},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 65},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 63 + "\n"},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 63 + "\uff10"},
        {"spec_version": "1.0", "proof_ref": "sha256:" + "0" * 64, "extra": 1},
    ], ids=repr)
    def test_any_other_claim_is_refused(self, claim):
        assert self.check(verification_context=claim).verified is False


class TestNumbersWithTwoReadingsAreNotBound:
    """Beyond +-2**53 an integer and the double holding it hash alike but read
    as two amounts (1000000000000000128 and 1.0000000000000001E+18): a token
    never binds such a checkout."""

    def setup_method(self):
        self.guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)

    def sign(self, checkout):
        return self.guard.sign_checkout(
            checkout, None, transaction_attempt_id="attempt-1", request_nonce="nonce-1")

    @pytest.mark.parametrize("value", [
        1000000000000000128, 1000000000000000128.0, 2**53 + 2, float(2**53 + 2),
        -(2**53 + 2), -float(2**53 + 2), 1e300,
    ], ids=repr)
    def test_not_signed(self, value):
        checkout = verified_checkout()
        checkout["note"] = value
        assert self.sign(checkout).token is None
        assert UCPVerifier(amount_format="decimal").verify_checkout(checkout).checkout_hash is None

    @pytest.mark.parametrize("value", [2**53, float(2**53), -(2**53), 2**53 - 1, 1e15 + 0.5], ids=repr)
    def test_bound_itself_is_signed(self, value):
        checkout = verified_checkout()
        checkout["note"] = value
        assert self.sign(checkout).token is not None

    def test_expected_checkout_beyond_the_bound_is_refused(self):
        token = self.sign(verified_checkout()).token
        other = verified_checkout()
        other["note"] = float(2**60)
        result = self.guard.verify_attestation(
            token, expected_transaction_attempt_id="attempt-1", expected_request_nonce="nonce-1",
            expected_checkout=other, consume=False)
        assert result.verified is False


class TestReceiptEvidenceIsAboutThisCheckout:
    """A receipt's document, a denial included, is about this checkout read
    in this guard's context, or the receipt carries none."""

    def receipt(self, guard, checkout):
        return guard.create_receipt(checkout, None, attestation_id="a-1", transaction_attempt_id="attempt-1")

    def test_a_denial_read_in_another_context_is_not_carried(self):
        class OtherContext:
            def verify_checkout(self, checkout):
                return UCPVerifier().verify_checkout(checkout)  # minor, not this guard's decimal

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=OtherContext())
        receipt = self.receipt(guard, failing_checkout())
        assert receipt["verified"] is False
        assert receipt["verification_context"] is None

    def test_a_denial_naming_another_checkout_is_not_carried(self):
        class OtherCheckout:
            def verify_checkout(self, checkout):
                result = UCPVerifier(amount_format="decimal").verify_checkout(checkout)
                result.checkout_hash = sha256_ref(verified_checkout())
                return result

        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET, verifier=OtherCheckout())
        receipt = self.receipt(guard, failing_checkout())
        assert receipt["verified"] is False
        assert receipt["verification_context"] is None

    def test_its_own_denial_is_carried(self):
        guard = AttestationGuard(amount_format="decimal", secret_key=SECRET)
        receipt = self.receipt(guard, failing_checkout())
        document = receipt["verification_context"]
        assert document["context"]["decision"]["admission"] == "DENY"
        assert document["context"]["evidence"]["evidence"]["checkout_hash"] == sha256_ref(failing_checkout())
