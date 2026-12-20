"""Core UCPVerifier class for verifying UCP transactions."""

from dataclasses import dataclass, field
from typing import Any

from qwed_ucp.canonical import CanonicalJsonError, checkout_ref
from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.guards.line_items import LineItemsGuard
from qwed_ucp.guards.money import MoneyGuard
from qwed_ucp.guards.schema import SchemaGuard
from qwed_ucp.guards.state import StateGuard
from qwed_ucp.types import TrustStatus, aggregate_status, reconcile_trust_status, writable


@dataclass
class GuardResult:
    """Result from a single guard verification."""
    
    guard_name: str
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None
    
    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


@dataclass
class UCPVerificationResult:
    """Result from full UCP verification."""
    
    verified: bool = False
    guards: list[GuardResult] = field(default_factory=list)
    error: str | None = None
    engine: str = "QWED-Deterministic-v1"
    verification_mode: str = "deterministic"
    status: TrustStatus | None = None
    # How the amounts were read: amount_format, spec_version, rounding_mode
    # and qwed_ucp_version (see qwed_ucp.context).
    context: dict = field(default_factory=dict)
    # "sha256:" and the SHA-256 of the checkout's canonical JSON (RFC 8785,
    # as the QWED Verification Context hashes), or None when the checkout
    # has no canonical encoding (not plain JSON, NaN, a lone surrogate,
    # nesting deeper than 64) or
    # holds a number beyond +-2**53, which the guards may read two ways.
    # Equal JSON values hash alike: 100 and 100.0 are one number, as the
    # guards read them.
    checkout_hash: str | None = None
    
    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)

    def to_verification_context(self) -> dict[str, Any]:
        """This result as a QWED Verification Context v1.0 document.

        Gate on ``document["context"]["decision"]["admission"] == "ADMIT"``,
        not on the verdict: a checkout proven wrong is ``VERIFIED`` with
        admission ``DENY``. See ``qwed_ucp.verification_context``.
        """
        from qwed_ucp.verification_context import verification_context

        return verification_context(self)
    
    def __str__(self) -> str:
        if self.verified:
            return "✅ All guards passed"
        failed = [g for g in self.guards if not g.verified]
        return f"❌ {len(failed)} guard(s) failed: {', '.join(g.guard_name for g in failed)}"


def _checkout_hash(checkout: Any) -> str | None:
    try:
        return checkout_ref(checkout)
    except CanonicalJsonError:
        return None


class UCPVerifier:
    """
    Verify UCP (Universal Commerce Protocol) transactions using QWED engines.
    
    Implements 4 verification guards:
    1. Money Guard - Verifies math calculations (cart totals, tax, discounts),
       working each component out again from its basis
    2. State Guard - Verifies checkout state machine logic
    3. Structure Guard - Verifies UCP schema compliance
    4. Line Items Guard - Verifies price × quantity and that the line items
       add up to the subtotal
    
    Amounts are integer minor units, as UCP 2026-08-25 defines them (10000
    is 100.00 USD). Pass ``amount_format="decimal"`` to read the decimal
    format of qwed-ucp before 0.7.0.

    Example:
        >>> verifier = UCPVerifier()
        >>> checkout = {
        ...     "ucp": {"version": "2026-08-25"},
        ...     "currency": "USD",
        ...     "tax_rate": 0.0825,
        ...     "line_items": [{"id": "li-1", "quantity": 1, "item": {"id": "sku-1", "price": 10000}}],
        ...     "totals": [
        ...         {"type": "subtotal", "amount": 10000},
        ...         {"type": "tax", "amount": 825},
        ...         {"type": "total", "amount": 10825}
        ...     ],
        ...     "status": "ready_for_complete"
        ... }
        >>> result = verifier.verify_checkout(checkout)
        >>> print(result.verified)
        True
    """
    
    def __init__(
        self,
        strict_mode: bool = True,
        *,
        context: ReadingContext | None = None,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """
        Initialize UCPVerifier.
        
        Args:
            strict_mode: Deprecated compatibility argument. Final checkout
                verification is always fail-closed and requires all mandatory
                guards to pass.
            context: How amounts are read; or give the options below.
            amount_format: ``"minor"`` (default) or ``"decimal"``
            spec_version: UCP version read in the minor format
                (default ``"2026-08-25"``)
            rounding_mode: ``"half_up"`` (default), ``"half_even"``,
                ``"down"`` or ``"up"``
        """
        self.strict_mode = strict_mode
        self.context = make_context(
            context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)
        self.money_guard = MoneyGuard(self.context)
        self.state_guard = StateGuard(self.context)
        self.schema_guard = SchemaGuard(context=self.context)
        self.line_items_guard = LineItemsGuard(self.context)
    
    def verify_checkout(self, checkout: dict[str, Any]) -> UCPVerificationResult:
        """
        Verify a UCP checkout object.
        
        Args:
            checkout: UCP checkout JSON object
            
        Returns:
            UCPVerificationResult with verification status and guard details
        """
        guards_results = []
        
        # Guard 1: Money Guard (Math verification)
        money_result = self._run_money_guard(checkout)
        guards_results.append(money_result)
        
        # Guard 2: State Guard (Logic verification)
        state_result = self._run_state_guard(checkout)
        guards_results.append(state_result)
        
        # Guard 3: Structure Guard (Schema validation)
        structure_result = self._run_structure_guard(checkout)
        guards_results.append(structure_result)

        # Guard 4: Line Items Guard (subtotal against the line items)
        guards_results.append(self._run_guard("Line Items Guard", self.line_items_guard, checkout))
        
        # Determine overall result.
        # Final trust-boundary verification is always fail-closed: all mandatory
        # guards must pass, regardless of compatibility flags.
        all_verified = all(g.verified for g in guards_results)
        
        # Aggregate status — propagate the most-severe guard status
        # (ENGINE_ERROR > QUARANTINED > FAILED > UNVERIFIABLE > UNSUPPORTED > PARTIAL > VERIFIED)
        status = aggregate_status([g.status for g in guards_results])
        
        # Get first error if any
        error = None
        for g in guards_results:
            if not g.verified and g.error:
                error = g.error
                break
        
        return UCPVerificationResult(
            verified=all_verified,
            status=status,
            guards=guards_results,
            error=error,
            context=self.context.as_dict(),
            checkout_hash=_checkout_hash(checkout),
        )
    
    def _run_guard(self, guard_name: str, guard: Any, checkout: dict[str, Any]) -> GuardResult:
        """Execute a guard safely and wrap its result."""
        try:
            result = guard.verify(checkout)
            return GuardResult(
                guard_name=guard_name,
                status=getattr(result, 'status', None),
                verified=result.verified,
                error=getattr(result, 'error', None),
                details=getattr(result, 'details', {})
            )
        except Exception as e:
            return GuardResult(
                guard_name=guard_name,
                status=TrustStatus.ENGINE_ERROR,
                verified=False,
                error=f"Guard execution error: {str(e)}"
            )

    def _run_money_guard(self, checkout: dict[str, Any]) -> GuardResult:
        """Run Money Guard to verify math calculations."""
        return self._run_guard("Money Guard", self.money_guard, checkout)

    def _run_state_guard(self, checkout: dict[str, Any]) -> GuardResult:
        """Run State Guard to verify checkout state logic."""
        return self._run_guard("State Guard", self.state_guard, checkout)

    def _run_structure_guard(self, checkout: dict[str, Any]) -> GuardResult:
        """Run Structure Guard to verify UCP schema compliance."""
        return self._run_guard("Structure Guard", self.schema_guard, checkout)
    
    def verify_totals_only(self, checkout: dict[str, Any]) -> GuardResult:
        """
        Quick verification of just the totals calculation.
        
        Use this for performance-critical paths where only math verification is needed.
        """
        return self._run_money_guard(checkout)
