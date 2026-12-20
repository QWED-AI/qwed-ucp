import heapq
import json
import os
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import jwt

from qwed_ucp.canonical import checkout_ref
from qwed_ucp.context import ReadingContext, context_matches, make_context
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable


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
        self.details = writable(self.details)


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


# Since 0.7.0 a token's verdict depends on its context (how the amounts were
# read). Issuer v3 (#80) changed checkout_hash to the canonical JSON hash of
# the QWED Verification Context ("sha256:" and RFC 8785, as the document's
# evidence names the checkout) and names that document's proof_ref. The
# issuer changed each time, so a reader of another version refuses these
# tokens instead of reading them otherwise, and this reader refuses theirs.
_ATTESTATION_ISSUER = "qwed-ucp-attestation/v3"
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


def _snapshot(checkout: Any) -> str:
    """The one copy of a checkout that is verified and hashed."""
    _check_plain_json(checkout)
    return json.dumps(checkout, sort_keys=True, allow_nan=False)


def _checkout_hash(checkout: Any) -> str:
    """"sha256:" and the SHA-256 of the checkout's canonical JSON (RFC 8785).

    The hash a Verification Context document's evidence names. Equal JSON
    values hash alike (100 and 100.0 are one number, as the guards read
    them); a checkout the encoding cannot hold (an integer no double holds
    exactly, a lone surrogate, any number beyond +-2**53, which the guards
    may read otherwise) raises ``CanonicalJsonError``, a ValueError.
    """
    _check_plain_json(checkout)
    return checkout_ref(checkout)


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


def _names_a_document(claim: Any) -> bool:
    """True for a token's ``verification_context`` claim as v3 writes it:
    exactly ``spec_version`` "1.0" and a ``sha256:`` ``proof_ref``."""
    if type(claim) is not dict or set(claim) != {"spec_version", "proof_ref"}:
        return False
    proof_ref = claim["proof_ref"]
    return (claim["spec_version"] == "1.0" and type(proof_ref) is str and len(proof_ref) == 71
            and proof_ref.startswith("sha256:") and all(c in "0123456789abcdef" for c in proof_ref[7:]))


def _admits(document: dict[str, Any]) -> bool:
    return document["context"]["decision"]["admission"] == "ADMIT"


def _names_checkout(document: dict[str, Any], checkout_hash: str) -> bool:
    return document["context"]["evidence"]["evidence"]["checkout_hash"] == checkout_hash


def _verification_document(derived: Any) -> dict[str, Any]:
    """The verifier result's Verification Context document (BLOCKED if it has none)."""
    from qwed_ucp.verification_context import verification_context

    return verification_context(derived)


@runtime_checkable
class ConsumedAttestationRegistry(Protocol):
    """Where consumed attestation ids are kept, so that each token verifies once.

    Every ``AttestationGuard`` that verifies tokens signed with the same key
    must use one shared registry: a token consumed through one registry is
    still fresh in another. The default registry lives in one process; give
    workers that run in several processes or hosts a shared one (see the
    README for a Redis example).
    """

    def consume(self, attestation_id: str, expires_at: int) -> bool:
        """Record ``attestation_id`` as consumed, atomically.

        Return ``True`` only when it was not consumed before and
        ``expires_at`` (Unix seconds, the token's ``exp``) is still ahead:
        refuse an expired token inside the same atomic step, since a record
        inserted after expiry may already be due to go. Keep the record at
        least until ``expires_at``, and longer if the clock can step back.
        Raise to refuse; the token is then refused.
        """
        ...

    def is_consumed(self, attestation_id: str) -> bool:
        """Return ``False`` only when ``attestation_id`` has not been consumed."""
        ...


class ConsumedAttestationRegistryFull(RuntimeError):
    """The registry holds as many unexpired ids as it may; no token is consumed."""


# How long sign_checkout's tokens live.
_TOKEN_LIFETIME_SECONDS = 3600
# Kept past a token's exp, so that a clock stepping back cannot revive one.
_EXPIRY_GRACE_SECONDS = 60


class InMemoryConsumedAttestationRegistry:
    """Consumed attestation ids of one process, each kept until its token expires.

    An id is kept for the time its token had left, and at least a token's
    lifetime (one hour), plus 60 seconds, measured on the monotonic clock: a
    wall clock that jumps forward does not drop it early, and one stepped back
    by up to an hour does not revive its token. A token already expired by the
    wall clock is refused, not recorded. The registry holds at most
    ``max_entries`` unexpired ids: when full it refuses new ones, and the
    tokens they belong to are refused, rather than forgetting an id whose
    token could still be replayed.

    It is shared only by guards in this process given the same instance.
    """

    DEFAULT_MAX_ENTRIES = 100_000

    def __init__(
        self,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError("max_entries must be a positive int")
        self._max_entries = max_entries
        self._clock = clock
        self._monotonic = monotonic
        self._keep_until: dict[str, float] = {}
        self._by_deadline: list[tuple[float, str]] = []
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            self._drop_expired()
            return len(self._keep_until)

    def consume(self, attestation_id: str, expires_at: int) -> bool:
        _check_registry_args(attestation_id, expires_at)
        with self._lock:
            self._drop_expired()
            if attestation_id in self._keep_until:
                return False
            left = expires_at - self._clock()
            if left <= 0:
                return False
            if len(self._keep_until) >= self._max_entries:
                raise ConsumedAttestationRegistryFull(
                    f"{self._max_entries} unexpired attestation ids are already held"
                )
            keep_until = self._monotonic() + max(left, _TOKEN_LIFETIME_SECONDS) + _EXPIRY_GRACE_SECONDS
            self._keep_until[attestation_id] = keep_until
            heapq.heappush(self._by_deadline, (keep_until, attestation_id))
            return True

    def is_consumed(self, attestation_id: str) -> bool:
        _check_registry_args(attestation_id)
        with self._lock:
            self._drop_expired()
            return attestation_id in self._keep_until

    def _drop_expired(self) -> None:
        now = self._monotonic()
        while self._by_deadline and self._by_deadline[0][0] < now:
            _, attestation_id = heapq.heappop(self._by_deadline)
            del self._keep_until[attestation_id]


def _check_registry_args(attestation_id: Any, expires_at: Any = 0) -> None:
    if type(attestation_id) is not str or not attestation_id:
        raise ValueError("attestation_id must be a non-empty str")
    if type(expires_at) is not int:
        raise ValueError("expires_at must be an int")


class AttestationGuard:
    """
    Generates cryptographic proofs (JWTs) for UCP verification results.

    A token is issued only for a checkout this guard has verified itself:
    ``sign_checkout`` runs the verifier on the checkout and signs nothing
    when it does not verify. ``verify_attestation`` reports ``verified=True``
    only for a token whose own ``verified`` claim is ``true``.
    """

    def __init__(
        self,
        secret_key: str = None,
        allow_insecure: bool = False,
        verifier: Any = None,
        consumed_registry: ConsumedAttestationRegistry | None = None,
        *,
        context: ReadingContext | None = None,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """
        Initialize AttestationGuard.

        Args:
            secret_key: Secret key for JWT signing (or set QWED_ATTESTATION_SECRET)
            allow_insecure: Allow dev mode with insecure default secret
            verifier: Verifier whose ``verify_checkout`` decides what is signed
                (default: ``UCPVerifier()``). It is trusted completely: a
                verifier that verifies everything gets everything signed. Its
                result must be one ``UCPVerifier.verify_checkout`` records, or
                one with the same fields: this guard's context
                (``result.context``), the four guards ``UCPVerifier`` runs,
                in its order, with statuses that agree with ``status`` and
                ``verified``, and the checkout's hash (``checkout_hash``).
                Its Verification Context document must admit the checkout,
                or nothing is signed. A wrapper that delegates to
                ``UCPVerifier`` and returns its result meets this; a
                verifier with its own guards does not.
            consumed_registry: Where consumed token ids are kept (default: a
                new ``InMemoryConsumedAttestationRegistry``, this guard's
                alone). Guards that verify tokens of the same key must share
                one, or a token consumed on one verifies again on another.
            context, amount_format, spec_version, rounding_mode: How the
                checkout's amounts are read (as for ``UCPVerifier``). Every
                token records this context, and ``verify_attestation``
                refuses a token without it or with another one. Default: the
                ``verifier``'s own ``context`` if it has one, else the
                default context. Giving one that differs from the
                verifier's raises ``ValueError``.
        """
        options = (context, amount_format, spec_version, rounding_mode)
        verifier_context = getattr(verifier, "context", None)
        if any(option is not None for option in options):
            self.context = make_context(
                context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)
            # Compared as recorded: in the decimal format the spec version
            # is not part of the context.
            if isinstance(verifier_context, ReadingContext) and verifier_context.as_dict() != self.context.as_dict():
                raise ValueError("the verifier reads amounts in another context than the one given")
        elif isinstance(verifier_context, ReadingContext):
            self.context = verifier_context
        else:
            self.context = make_context()
        if consumed_registry is None:
            consumed_registry = InMemoryConsumedAttestationRegistry()
        elif not (
            callable(getattr(consumed_registry, "consume", None))
            and callable(getattr(consumed_registry, "is_consumed", None))
        ):
            raise TypeError("consumed_registry must have consume() and is_consumed()")
        self._consumed_registry = consumed_registry
        self._verifier = verifier
        self.secret = secret_key or os.environ.get("QWED_ATTESTATION_SECRET")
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

            snapshot, derived, checkout_verified = self._verify_snapshot(checkout)
            if not checkout_verified:
                status = getattr(derived, "status", None)
                reason = getattr(derived, "error", None) or getattr(status, "name", status)
                if status is TrustStatus.VERIFIED and getattr(derived, "verified", None) is True:
                    reason = "the verifier's result does not record this guard's context"
                return AttestationResult(
                    verified=False,
                    status=status if isinstance(status, TrustStatus) and status is not TrustStatus.VERIFIED
                    else TrustStatus.FAILED,
                    error=f"Checkout did not verify; no attestation issued: {reason}",
                )
            if verification_result is not None and not _caller_marked_verified(verification_result):
                return AttestationResult(
                    verified=False,
                    error="verification_result is not marked verified; no attestation issued",
                )

            verified = True
            errors: list = []
            signed_guards = [g.guard_name for g in derived.guards]

            # Hash of the verified snapshot links the attestation without storing PII
            checkout_hash = _checkout_hash(snapshot)
            # The token names the verifier's Verification Context document,
            # which must admit this very checkout.
            document = _verification_document(derived)
            if (document["context"]["decision"]["admission"] != "ADMIT"
                    or document["context"]["evidence"]["evidence"]["checkout_hash"] != checkout_hash):
                return AttestationResult(
                    verified=False,
                    status=TrustStatus.FAILED,
                    error="Checkout did not verify; no attestation issued: the verifier's result "
                    "is not a Verification Context that admits this checkout",
                )
            attestation_id = str(uuid.uuid4())

            payload = {
                "iss": _ATTESTATION_ISSUER,
                "jti": attestation_id,
                "iat": int(time.time()),
                "exp": int(time.time()) + _TOKEN_LIFETIME_SECONDS,
                "checkout_hash": checkout_hash,
                "transaction_attempt_id": transaction_attempt_id,
                "request_nonce": request_nonce,
                "session_id": session_id,
                "merchant_id": merchant_id,
                "previous_attestation_id": previous_attestation_id,
                "verified": verified,
                "status": TrustStatus.VERIFIED.name,
                "guards_passed": signed_guards,
                "errors": errors,
                "verification_context": {
                    "spec_version": document["spec_version"],
                    "proof_ref": document["context"]["evidence"]["proof_ref"],
                },
                "context": self.context.as_dict(),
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
        and ``status`` is ``"VERIFIED"``), read in this guard's context.
        Tokens issued before 0.4.0 carry no ``status``, and tokens issued
        before 0.7.0 no ``context``; both are refused.

        "Consumed" is as this guard's ``consumed_registry`` records it: only
        guards given the same registry see each other's tokens, and a guard
        made per request starts with an empty one.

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
            consume: Record the token as consumed when it verifies (default).
                ``False`` only checks that it is unconsumed, leaving its one
                use for a later call.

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
            if type(attestation_id) is not str or not attestation_id:
                raise jwt.InvalidTokenError("Attestation jti must be a non-empty string")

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
            # A v3 token names the Verification Context document that
            # admitted its checkout; one that does not is not a v3 token.
            if not _names_a_document(payload.get("verification_context")):
                return AttestationResult(
                    verified=False,
                    error="Attestation names no Verification Context document",
                    details=payload,
                )
            # A token says a checkout verified when read in its context; in
            # another (amounts as decimals rather than minor units, say) the
            # same checkout means other amounts.
            if not context_matches(payload.get("context"), self.context):
                return AttestationResult(
                    verified=False,
                    error="Invalid attestation context: the token was not issued for this reading "
                    f"context ({self.context.as_dict()})",
                    details=payload,
                )
            if expected_checkout is not None:
                expected_hash = _checkout_hash(expected_checkout)
                if payload.get("checkout_hash") != expected_hash:
                    return AttestationResult(
                        verified=False,
                        error="Invalid attestation context: checkout binding mismatch",
                        details=payload,
                    )

            refusal = self._consume_once(attestation_id, payload["exp"], consume)
            if refusal is not None:
                return AttestationResult(verified=False, error=refusal, details=payload)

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
            Receipt dictionary, with the ``context`` the checkout was read in
        """
        checkout_verified, derived_error, document = self._receipt_evidence(checkout)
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
        # And only where it says what the receipt says: never an ADMIT
        # document in a receipt that is not verified (the caller marked the
        # result failed).
        if document is not None and _admits(document) is not verified:
            document = None
        receipt_id = f"QWED-{attestation_id.upper()}"

        return {
            "receipt_id": receipt_id,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "attestation_id": attestation_id,
            "transaction_attempt_id": transaction_attempt_id,
            "previous_receipt_id": previous_receipt_id,
            "verified": verified,
            # The verifier's document: ADMIT exactly when verified is true;
            # None when it would say otherwise or there is none.
            "verification_context": document,
            "context": self.context.as_dict(),
            "errors": errors,
        }

    def _receipt_evidence(self, checkout: Any) -> tuple[bool, str | None, dict[str, Any] | None]:
        """Whether the checkout verified, the verifier's error, and its
        document, or None when the document is not about this checkout.

        The document is evidence about this checkout, read in this guard's
        context, or it is not carried at all, whatever the verdict: a denial
        about another checkout or another reading is not this receipt's
        evidence.
        """
        try:
            snapshot, derived, checkout_verified = self._verify_snapshot(checkout)
            derived_error = getattr(derived, "error", None)
            document = _verification_document(derived)
            if not (context_matches(getattr(derived, "context", None), self.context)
                    and _names_checkout(document, _checkout_hash(snapshot))):
                document = None
            if checkout_verified and (document is None or not _admits(document)):
                checkout_verified = False
                derived_error = derived_error or (
                    "the verifier's result is not a Verification Context that admits this checkout")
            return checkout_verified, derived_error, document
        except Exception as e:
            return False, f"Checkout could not be verified: {e}", None

    def _consume_once(self, attestation_id: str, exp: Any, consume: bool) -> str | None:
        """Consume the id (or, with ``consume=False``, check it is unconsumed).

        Returns why the token is refused, or None. Anything but an exact
        ``True`` from ``consume`` or ``False`` from ``is_consumed``, and any
        error from the registry, refuses the token.
        """
        try:
            if consume:
                fresh = self._consumed_registry.consume(attestation_id, int(exp)) is True
            else:
                fresh = self._consumed_registry.is_consumed(attestation_id) is False
        except ConsumedAttestationRegistryFull as e:
            return f"Attestation not consumed: the consume-once registry is full ({e})"
        except Exception as e:
            return f"Attestation not consumed: the consume-once registry failed ({type(e).__name__}: {e})"
        if not fresh:
            return "Invalid attestation: Attestation token has already been consumed or has expired"
        return None

    def _verify_snapshot(self, checkout: Any) -> tuple[Any, Any, bool]:
        """Copy the checkout once, verify that snapshot, and say whether it verified.

        The snapshot is what is verified and what is hashed, so a token binds
        exactly the content that verified. Raises on a checkout that is not
        plain JSON.
        """
        text = _snapshot(checkout)
        # The verifier gets its own copy: what it does to it reaches neither
        # the caller's checkout nor the hashed snapshot.
        snapshot, derived = json.loads(text), self._get_verifier().verify_checkout(json.loads(text))
        # The token claims this guard's context, so the verdict must have
        # been reached in it: a verifier (or a wrapper around one) that read
        # the amounts another way, or does not say how, gets nothing signed.
        checkout_verified = (
            getattr(derived, "status", None) is TrustStatus.VERIFIED
            and getattr(derived, "verified", None) is True
            and context_matches(getattr(derived, "context", None), self.context)
        )
        return snapshot, derived, checkout_verified

    def _get_verifier(self):
        """The verifier that decides what is signed (imported here: core imports the guards)."""
        if self._verifier is None:
            from qwed_ucp.core import UCPVerifier

            self._verifier = UCPVerifier(context=self.context)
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
