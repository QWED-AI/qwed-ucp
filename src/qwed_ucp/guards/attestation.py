import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt

from qwed_ucp.types import TrustStatus, reconcile_trust_status


@dataclass
class AttestationResult:
    """Result from attestation signing."""
    
    token: str | None = None
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    engine: str = "QWED-Deterministic-v1"
    verification_mode: str = "deterministic"
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)


def _normalize_verification_result(verification_result):
    """Extract verified/errors from UCPVerificationResult dataclass or legacy dict."""
    if hasattr(verification_result, "verified"):
        return (
            verification_result.verified,
            [verification_result.error] if verification_result.error else [],
        )
    return (
        verification_result.get("verified", False),
        verification_result.get("errors", []),
    )


_ATTESTATION_ISSUER = "qwed-ucp-attestation"
_JSON_SCALARS = (str, int, float, bool, type(None))


def _check_plain_json(value: Any, path: str = "checkout") -> None:
    """Refuse anything but exact JSON types: no subclasses, which can report
    one content to the encoder and hold another."""
    kind = type(value)
    if kind is dict:
        for key, item in dict.items(value):
            if type(key) is not str:
                raise ValueError(f"{path}: keys must be strings")
            _check_plain_json(item, f"{path}.{key}")
    elif kind is list:
        for index, item in enumerate(list.__iter__(value)):
            _check_plain_json(item, f"{path}[{index}]")
    elif kind not in _JSON_SCALARS:
        raise ValueError(f"{path}: {kind.__name__} is not a plain JSON value")


def _canonical_checkout(checkout: Any) -> str:
    """The one encoding of a checkout that is verified, hashed and compared."""
    _check_plain_json(checkout)
    return json.dumps(checkout, sort_keys=True, allow_nan=False)


def _checkout_hash(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _caller_marked_verified(verification_result) -> bool:
    """True only when a caller-supplied result says, exactly, that it verified.

    The attestation never takes its verdict from this value; it is read only
    so that a result the caller marks as failed is never signed. A status,
    as an attribute or a dict key, must be VERIFIED where there is one.
    """
    if isinstance(verification_result, dict):
        if "status" in verification_result and verification_result["status"] not in (
            TrustStatus.VERIFIED,
            TrustStatus.VERIFIED.name,
        ):
            return False
        return verification_result.get("verified") is True
    status = getattr(verification_result, "status", None)
    if status is not None and status is not TrustStatus.VERIFIED:
        return False
    if hasattr(verification_result, "verified"):
        return verification_result.verified is True
    return False


class AttestationGuard:
    """
    Generates cryptographic proofs (JWTs) for UCP verification results.

    A token is issued only for a checkout this guard has verified itself:
    ``sign_checkout`` runs the verifier on the checkout and signs nothing
    when it does not verify. ``verify_attestation`` reports ``verified=True``
    only for a token whose own ``verified`` claim is ``true``.
    """

    def __init__(self, secret_key: str = None, allow_insecure: bool = False, verifier: Any = None):
        """
        Initialize AttestationGuard.

        Args:
            secret_key: Secret key for JWT signing (or set QWED_ATTESTATION_SECRET)
            allow_insecure: Allow dev mode with insecure default secret
            verifier: Verifier whose ``verify_checkout`` decides what is signed
                (default: ``UCPVerifier()``). It is trusted completely: a
                verifier that verifies everything gets everything signed.
        """
        self._verifier = verifier
        self.secret = secret_key or os.environ.get("QWED_ATTESTATION_SECRET")
        self._consumed_attestation_ids: set[str] = set()
        self._consumed_attestation_ids_lock = threading.Lock()
        if not self.secret:
            if allow_insecure or os.environ.get("QWED_DEV_MODE") == "1":
                # Generate random secret for dev mode - not hardcoded
                self.secret = secrets.token_hex(32)
            else:
                raise ValueError("QWED_ATTESTATION_SECRET required. Set allow_insecure=True for dev mode.")
    
    def sign_checkout(
        self,
        checkout: dict[str, Any],
        verification_result: Any,
        guards_passed: list = None,
        *,
        transaction_attempt_id: str,
        request_nonce: str,
        session_id: str | None = None,
        merchant_id: str | None = None,
        previous_attestation_id: str | None = None,
    ) -> AttestationResult:
        """
        Create a JWT attesting that a checkout was verified.

        The verdict is this guard's own: it runs the verifier on ``checkout``
        and signs only if the checkout verifies. A checkout that does not
        verify, or a ``verification_result`` that is not marked verified,
        gets no token (``verified=False``, ``token=None``). The token's
        ``guards_passed`` are the verifier's guards.

        Args:
            checkout: The UCP checkout object, plain JSON values only (exact
                dict, list, str, int, float, bool, None; no NaN or infinity)
            verification_result: The caller's UCPVerificationResult or dict,
                or None. It never makes a checkout verify; a result not marked
                verified (``verified is True``, and ``status`` VERIFIED when
                it has one, as an attribute or a key) stops the signing.
            guards_passed: Ignored; the verifier's passing guards are signed.
            transaction_attempt_id: Unique ID for this verification attempt
            request_nonce: One-time nonce bound to this verification event
            session_id: Optional session binding
            merchant_id: Optional merchant binding
            previous_attestation_id: Optional audit-chain predecessor

        Returns:
            AttestationResult with a signed JWT token, or with no token and
            ``verified=False`` when the checkout does not verify
        """
        try:
            if not transaction_attempt_id:
                raise ValueError("transaction_attempt_id is required for attestation")
            if not request_nonce:
                raise ValueError("request_nonce is required for attestation")

            canonical, derived, checkout_verified = self._verify_snapshot(checkout)
            if not checkout_verified:
                status = getattr(derived, "status", None)
                return AttestationResult(
                    verified=False,
                    status=status if isinstance(status, TrustStatus) and status is not TrustStatus.VERIFIED
                    else TrustStatus.FAILED,
                    error="Checkout did not verify; no attestation issued: "
                    f"{getattr(derived, 'error', None) or getattr(status, 'name', status)}",
                )
            if verification_result is not None and not _caller_marked_verified(verification_result):
                return AttestationResult(
                    verified=False,
                    error="verification_result is not marked verified; no attestation issued",
                )

            verified = True
            errors: list = []
            guards_passed = [g.guard_name for g in derived.guards]

            # Hash of the verified snapshot links the attestation without storing PII
            checkout_hash = _checkout_hash(canonical)
            attestation_id = str(uuid.uuid4())

            payload = {
                "iss": _ATTESTATION_ISSUER,
                "jti": attestation_id,
                "iat": int(time.time()),
                "exp": int(time.time()) + 3600,  # 1 hour expiry
                "checkout_hash": checkout_hash,
                "transaction_attempt_id": transaction_attempt_id,
                "request_nonce": request_nonce,
                "session_id": session_id,
                "merchant_id": merchant_id,
                "previous_attestation_id": previous_attestation_id,
                "verified": verified,
                "status": TrustStatus.VERIFIED.name,
                "guards_passed": guards_passed,
                "errors": errors,
                "engine": "QWED-Deterministic-v1",
                "verification_mode": "deterministic"
            }
            
            token = jwt.encode(payload, self.secret, algorithm="HS256")
            
            return AttestationResult(
                token=token,
                verified=True,
                details={
                    "attestation_id": attestation_id,
                    "checkout_hash": checkout_hash,
                    "transaction_attempt_id": transaction_attempt_id,
                    "request_nonce": request_nonce,
                    "session_id": session_id,
                    "merchant_id": merchant_id,
                    "previous_attestation_id": previous_attestation_id,
                    "issued_at": payload["iat"],
                    "expires_at": payload["exp"]
                }
            )
        except Exception as e:
            return AttestationResult(
                verified=False,
                error=f"Failed to create attestation: {str(e)}"
            )
    
    def verify_attestation(
        self,
        token: str,
        *,
        expected_transaction_attempt_id: str,
        expected_request_nonce: str,
        expected_session_id: str | None = None,
        expected_merchant_id: str | None = None,
        expected_checkout: Any = None,
        consume: bool = True,
    ) -> AttestationResult:
        """
        Verify a QWED-UCP attestation token.

        ``verified=True`` means: the token was issued by this guard's key and
        issuer, is unexpired, matches the expected bindings, has not been
        consumed, and attests a verified checkout (``verified`` is ``true``
        and ``status`` is ``"VERIFIED"``). Tokens issued before 0.4.0 carry no
        ``status`` and are refused.

        Args:
            token: JWT token to verify
            expected_transaction_attempt_id: Expected attempt binding
            expected_request_nonce: Expected nonce binding
            expected_session_id: Optional expected session binding
            expected_merchant_id: Optional expected merchant binding
            expected_checkout: The checkout the receiver is about to act on.
                When given, the token must hash exactly this checkout. Pass
                it: without it the token proves that *a* checkout verified
                for this attempt and nonce, not which one.
            consume: Mark the attestation as consumed after successful verification

        Returns:
            AttestationResult with decoded payload
        """
        try:
            payload = jwt.decode(
                token,
                self.secret,
                algorithms=["HS256"],
                issuer=_ATTESTATION_ISSUER,
                options={"require": ["exp", "iat", "iss", "jti"]},
            )

            self._validate_attestation_context(
                payload,
                expected_transaction_attempt_id=expected_transaction_attempt_id,
                expected_request_nonce=expected_request_nonce,
                expected_session_id=expected_session_id,
                expected_merchant_id=expected_merchant_id,
            )

            attestation_id = payload.get("jti")
            if not attestation_id:
                raise jwt.InvalidTokenError("Attestation missing jti")

            # A valid signature only says who issued the token. The checkout
            # verified only if the token says so, exactly: the JSON value
            # true and status "VERIFIED" (tokens from before 0.4.0, which
            # could attest failed checkouts, have no status).
            if payload.get("verified") is not True or payload.get("status") != TrustStatus.VERIFIED.name:
                return AttestationResult(
                    verified=False,
                    error="Attestation does not attest a verified checkout",
                    details=payload,
                )
            if expected_checkout is not None:
                expected_hash = _checkout_hash(_canonical_checkout(expected_checkout))
                if payload.get("checkout_hash") != expected_hash:
                    return AttestationResult(
                        verified=False,
                        error="Invalid attestation context: checkout binding mismatch",
                        details=payload,
                    )

            with self._consumed_attestation_ids_lock:
                if attestation_id in self._consumed_attestation_ids:
                    raise jwt.InvalidTokenError("Attestation token has already been consumed")
                if consume:
                    self._consumed_attestation_ids.add(attestation_id)

            return AttestationResult(
                token=token,
                verified=True,
                details=payload
            )
        except ValueError as e:
            return AttestationResult(
                verified=False,
                error=f"Invalid attestation context: {str(e)}"
            )
        except jwt.ExpiredSignatureError:
            return AttestationResult(
                verified=False,
                error="Attestation token expired"
            )
        except jwt.InvalidTokenError as e:
            return AttestationResult(
                verified=False,
                error=f"Invalid attestation: {str(e)}"
            )
    
    def create_receipt(
        self,
        checkout: dict[str, Any],
        verification_result: Any,
        *,
        attestation_id: str,
        transaction_attempt_id: str,
        previous_receipt_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Create a verification receipt (non-cryptographic summary).

        ``verified`` in the receipt is this guard's verdict on ``checkout``,
        as in ``sign_checkout``: true only when the verifier verifies it and
        a ``verification_result`` given is marked verified.

        Args:
            checkout: The UCP checkout object
            verification_result: UCPVerificationResult (preferred) or dict;
                its errors are recorded, its verdict can only lower the receipt's
            attestation_id: Unique attestation ID for audit linkage
            transaction_attempt_id: Verification attempt binding
            previous_receipt_id: Optional audit-chain predecessor

        Returns:
            Receipt dictionary
        """
        try:
            _, derived, checkout_verified = self._verify_snapshot(checkout)
            derived_error = getattr(derived, "error", None)
        except Exception as e:
            checkout_verified, derived_error = False, f"Checkout could not be verified: {e}"
        caller_verified = verification_result is None or _caller_marked_verified(verification_result)
        verified = checkout_verified and caller_verified
        errors = []
        if derived_error:
            errors.append(derived_error)
        if verification_result is not None:
            try:
                errors.extend(e for e in _normalize_verification_result(verification_result)[1] if e not in errors)
            except Exception as e:
                verified = False
                errors.append(f"verification_result could not be read: {e}")
        if not verified and not errors:
            errors.append("verification_result is not marked verified")
        receipt_id = f"QWED-{attestation_id.upper()}"

        return {
            "receipt_id": receipt_id,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "attestation_id": attestation_id,
            "transaction_attempt_id": transaction_attempt_id,
            "previous_receipt_id": previous_receipt_id,
            "verified": verified,
            "engine": "QWED-Deterministic-v1",
            "verification_mode": "deterministic",
            "errors": errors,
        }

    def _verify_snapshot(self, checkout: Any) -> tuple[str, Any, bool]:
        """Encode the checkout once, verify that snapshot, and say whether it verified.

        The snapshot is what is verified and what is hashed, so a token binds
        exactly the content that verified. Raises on a checkout that is not
        plain JSON.
        """
        canonical = _canonical_checkout(checkout)
        derived = self._get_verifier().verify_checkout(json.loads(canonical))
        checkout_verified = (
            getattr(derived, "status", None) is TrustStatus.VERIFIED
            and getattr(derived, "verified", None) is True
        )
        return canonical, derived, checkout_verified

    def _get_verifier(self):
        """The verifier that decides what is signed (imported here: core imports the guards)."""
        if self._verifier is None:
            from qwed_ucp.core import UCPVerifier

            self._verifier = UCPVerifier()
        return self._verifier

    def _validate_attestation_context(
        self,
        payload: dict[str, Any],
        *,
        expected_transaction_attempt_id: str,
        expected_request_nonce: str,
        expected_session_id: str | None,
        expected_merchant_id: str | None,
    ) -> None:
        """Fail closed when attestation context does not match expected event binding."""
        required_fields = {
            "jti": payload.get("jti"),
            "transaction_attempt_id": payload.get("transaction_attempt_id"),
            "request_nonce": payload.get("request_nonce"),
        }
        missing_fields = [field for field, value in required_fields.items() if not value]
        if missing_fields:
            raise ValueError(f"missing required attestation fields: {', '.join(missing_fields)}")

        if payload["transaction_attempt_id"] != expected_transaction_attempt_id:
            raise ValueError("transaction attempt binding mismatch")
        if payload["request_nonce"] != expected_request_nonce:
            raise ValueError("request nonce binding mismatch")
        if expected_session_id is not None and payload.get("session_id") != expected_session_id:
            raise ValueError("session binding mismatch")
        if expected_merchant_id is not None and payload.get("merchant_id") != expected_merchant_id:
            raise ValueError("merchant binding mismatch")
