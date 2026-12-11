"""Tests for Attestation Guard replay/context hardening."""

import copy
import secrets
import time
import uuid

import jwt
import pytest

from qwed_ucp.core import UCPVerificationResult, UCPVerifier
from qwed_ucp.guards.attestation import AttestationGuard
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


def forged_payload(**overrides):
    """A payload signed with the guard's own secret, as an older or other signer could."""
    now = int(time.time())
    payload = {
        "iss": "qwed-ucp-attestation",
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + 3600,
        "checkout_hash": "0" * 64,
        "transaction_attempt_id": "attempt-1",
        "request_nonce": "nonce-1",
        "verified": True,
        "status": "VERIFIED",
    }
    payload.update(overrides)
    return {k: v for k, v in payload.items() if v is not _DROP}


_DROP = object()


class TestAttestationGuard:
    """Attestation replay and binding tests."""

    def setup_method(self):
        self.guard = AttestationGuard(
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
        self.guard = AttestationGuard(secret_key=SECRET)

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
        assert payload["guards_passed"] == ["Money Guard", "State Guard", "Structure Guard"]
        assert payload["errors"] == []

    def test_verifier_failure_is_not_signed(self):
        class RaisingVerifier:
            def verify_checkout(self, checkout):
                raise RuntimeError("engine down")

        guard = AttestationGuard(secret_key=SECRET, verifier=RaisingVerifier())
        signed = guard.sign_checkout(
            verified_checkout(), {"verified": True},
            transaction_attempt_id="attempt-1", request_nonce="nonce-1",
        )
        assert signed.verified is False
        assert signed.token is None

    def test_checkout_changed_after_verification_is_judged_as_signed(self):
        """The guard verifies the checkout it hashes, not an earlier copy."""
        checkout = verified_checkout()
        result = UCPVerifier().verify_checkout(checkout)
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

    def test_checkout_hash_is_unchanged_for_a_verified_checkout(self):
        """The token's checkout_hash is the same encoding as before the fix."""
        import hashlib
        import json
        checkout = verified_checkout()
        signed = self.sign(checkout, None)
        assert signed.details["checkout_hash"] == hashlib.sha256(
            json.dumps(checkout, sort_keys=True).encode("utf-8")
        ).hexdigest()


class TestVerifyAttestationReadsTheVerdict:
    """GHSA-qfqr-mpqv-rhrv: a valid signature is not a verified checkout."""

    def setup_method(self):
        self.guard = AttestationGuard(secret_key=SECRET)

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

    @pytest.mark.parametrize("iss", ["qwed-attestation-service", "qwed-ucp-attestation ", "", "QWED-UCP-ATTESTATION"])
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
        assert payload["jti"] not in self.guard._consumed_attestation_ids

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
        self.guard = AttestationGuard(secret_key=SECRET)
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
        return AttestationGuard(secret_key=SECRET, verifier=verifier)

    def sign(self, guard, checkout, result=None):
        return guard.sign_checkout(
            checkout, result, transaction_attempt_id="attempt-1", request_nonce="nonce-1"
        )

    def test_token_hashes_exactly_what_the_verifier_saw(self):
        seen = []

        class Spy:
            def verify_checkout(self, checkout):
                seen.append(copy.deepcopy(checkout))
                return UCPVerifier().verify_checkout(checkout)

        signed = self.sign(self.guard_with(Spy()), verified_checkout())
        assert signed.verified is True
        import hashlib
        import json
        assert signed.details["checkout_hash"] == hashlib.sha256(
            json.dumps(seen[0], sort_keys=True).encode("utf-8")
        ).hexdigest()

    def test_verifier_that_changes_its_input_changes_neither_the_checkout_nor_the_hash(self):
        """The verifier gets a copy: what it does to it reaches neither the caller's
        checkout nor the signed hash."""
        class Mutating:
            def verify_checkout(self, checkout):
                result = UCPVerifier().verify_checkout(checkout)
                checkout["totals"][-1]["amount"] = 1.00
                return result

        checkout = verified_checkout()
        before = copy.deepcopy(checkout)
        signed = self.sign(self.guard_with(Mutating()), checkout)
        assert signed.verified is True
        assert checkout == before
        import hashlib
        import json
        assert signed.details["checkout_hash"] == hashlib.sha256(
            json.dumps(before, sort_keys=True).encode("utf-8")
        ).hexdigest()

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

        signed = self.sign(AttestationGuard(secret_key=SECRET), Lying(failing_checkout()))
        assert (signed.verified, signed.token) == (False, None)

    def test_lying_list_iter_is_refused(self):
        good_totals = verified_checkout()["totals"]

        class LyingList(list):
            def __iter__(self):
                return iter(good_totals)

        checkout = failing_checkout()
        checkout["totals"] = LyingList(checkout["totals"])
        signed = self.sign(AttestationGuard(secret_key=SECRET), checkout)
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
        signed = self.sign(AttestationGuard(secret_key=SECRET), checkout)
        assert (signed.verified, signed.token) == (False, None)


class TestCallerResultCanOnlyStopSigning:
    """A caller's result with a failing status stops signing, as an attribute or a key."""

    def sign(self, result):
        return AttestationGuard(secret_key=SECRET).sign_checkout(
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
        return AttestationGuard(secret_key=SECRET).create_receipt(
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


if __name__ == "__main__":
    pytest.main([__file__, "-v"])