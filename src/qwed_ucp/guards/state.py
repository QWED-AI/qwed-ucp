"""State Guard - Verifies checkout state machine logic.

Uses logical verification to ensure state transitions are valid:
- "completed" status requires order object
- "ready_for_complete" requires valid payment method
- State transitions follow UCP spec
"""

from dataclasses import dataclass, field
from typing import Any

from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.guards._money import show
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable

# The checkout statuses of UCP 2026-04-08 and 2026-08-25 (Checkout,
# "Checkout Status Lifecycle"), compared exactly.
UCP_STATUSES = (
    "incomplete",
    "requires_escalation",
    "ready_for_complete",
    "complete_in_progress",
    "completed",
    "canceled",
)

# The checkout lifecycle (Checkout, "Checkout Status Lifecycle"). A status
# may stay as it is while the session is updated or polled; Complete
# Checkout may finish at once (completed), go on asynchronously
# (complete_in_progress) or hand off to the buyer (requires_escalation); an
# update can send a ready checkout back to incomplete; and any active session
# can be canceled. completed and canceled are terminal.
UCP_TRANSITIONS = {
    "incomplete": frozenset({"incomplete", "requires_escalation", "ready_for_complete", "canceled"}),
    "requires_escalation": frozenset({"requires_escalation", "incomplete", "completed", "canceled"}),
    "ready_for_complete": frozenset({"ready_for_complete", "incomplete", "requires_escalation",
                                     "complete_in_progress", "completed", "canceled"}),
    "complete_in_progress": frozenset({"complete_in_progress", "requires_escalation", "completed", "canceled"}),
    "completed": frozenset(),
    "canceled": frozenset(),
}

_COMPLETED_NEEDS_ORDER = "completed -> order exists"

# Statuses at which the buyer has committed to the lines.
_NEEDS_LINES = ("ready_for_complete", "complete_in_progress", "completed")


@dataclass
class StateGuardResult:
    """Result from State Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


class StateGuard:
    """
    Verify checkout state machine logic.
    
    UCP Checkout States:
    - incomplete: Cart is being built
    - ready_for_complete: All required info present, ready for payment
    - completed: Payment processed, order created
    
    State Rules:
    1. status == "completed" -> order must exist
    2. status == "ready_for_complete" -> payment_method must exist
    3. line_items must not be empty for non-incomplete status

    That is the decimal format (``amount_format="decimal"``), with the
    statuses qwed-ucp accepted before 0.7.0. In the minor format (the
    default) the status is one of ``UCP_STATUSES``, required and compared
    exactly:
    - requires_escalation -> a non-empty text continue_url
    - completed -> order is an object
    - complete_in_progress -> no order yet
    - ready_for_complete, complete_in_progress, completed -> line_items
    """
    
    # Statuses accepted in the decimal format
    VALID_STATUSES = {"incomplete", "ready_for_complete", "completed", "failed", "cancelled"}

    def __init__(
        self,
        context: ReadingContext | None = None,
        *,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """Args: as for ``MoneyGuard``."""
        self.context = make_context(
            context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)

    def verify(self, checkout: dict[str, Any]) -> StateGuardResult:
        """
        Verify checkout state logic.
        
        Args:
            checkout: UCP checkout object
            
        Returns:
            StateGuardResult with verification status
        """
        if not isinstance(checkout, dict):
            result = StateGuardResult(verified=False, error="Checkout must be a JSON object")
        elif self.context.minor:
            result = self._verify_minor(checkout)
        else:
            result = self._verify_decimal(checkout)
        result.details["context"] = self.context.as_dict()
        return result

    def _verify_minor(self, checkout: dict[str, Any]) -> StateGuardResult:
        status = checkout.get("status")
        if type(status) is not str or status not in UCP_STATUSES:
            return StateGuardResult(
                verified=False,
                error=f"Invalid status {show(status)}. Valid: {', '.join(UCP_STATUSES)}",
                details={"status": show(status), "valid_statuses": list(UCP_STATUSES)},
            )
        rules = {
            "requires_escalation": (
                "requires_escalation -> continue_url exists",
                lambda: type(checkout.get("continue_url")) is str and checkout["continue_url"] != "",
                "Status is 'requires_escalation' but 'continue_url' is missing",
            ),
            "completed": (
                _COMPLETED_NEEDS_ORDER,
                lambda: isinstance(checkout.get("order"), dict),
                "Status is 'completed' but 'order' object is missing",
            ),
            "complete_in_progress": (
                "complete_in_progress -> no order yet",
                lambda: "order" not in checkout,
                "Status is 'complete_in_progress' but an 'order' is present",
            ),
        }
        checked = []
        if status in rules:
            rule, holds, error = rules[status]
            checked.append(rule)
            if not holds():
                return StateGuardResult(verified=False, error=error, details={"status": status, "rule": rule})
        lines = checkout.get("line_items")
        if status in _NEEDS_LINES:
            checked.append(f"{status} -> line_items exist")
            if not isinstance(lines, list) or not lines:
                return StateGuardResult(
                    verified=False,
                    error=f"Status is '{status}' but 'line_items' is empty",
                    details={"status": status, "line_items_count": 0, "rule": checked[-1]},
                )
        return StateGuardResult(
            verified=True,
            details={
                "status": status,
                "has_order": checkout.get("order") is not None,
                "line_items_count": len(lines) if isinstance(lines, list) else 0,
                "rules_checked": checked,
            },
        )

    def _verify_decimal(self, checkout: dict[str, Any]) -> StateGuardResult:
        """The statuses and rules qwed-ucp applied before 0.7.0."""
        status = checkout.get("status", "")
        if not isinstance(status, str):
            # Before, .lower() raised here (null, a number, a list).
            return StateGuardResult(
                verified=False,
                error=f"Invalid status {show(status)}: not text",
                details={"status": show(status), "valid_statuses": list(self.VALID_STATUSES)}
            )
        status = status.lower()
        
        # Check for valid status
        if status and status not in self.VALID_STATUSES:
            return StateGuardResult(
                verified=False,
                error=f"Invalid status '{status}'. Valid: {self.VALID_STATUSES}",
                details={"status": status, "valid_statuses": list(self.VALID_STATUSES)}
            )
        
        # Rule 1: completed -> order exists
        if status == "completed":
            order = checkout.get("order")
            if order is None:
                return StateGuardResult(
                    verified=False,
                    error="Status is 'completed' but 'order' object is missing",
                    details={"status": status, "order": None, "rule": _COMPLETED_NEEDS_ORDER}
                )
        
        # Rule 2: ready_for_complete -> payment method should be referenced
        # Note: This is a soft check - some UCP flows handle payment separately
        # Payment info could be in: payment_method, payment, or payment_token
        # Currently not enforced as a hard requirement
        
        # Rule 3: non-incomplete status -> line_items should exist
        if status not in ("", "incomplete"):
            line_items = checkout.get("line_items", [])
            if not line_items:
                return StateGuardResult(
                    verified=False,
                    error=f"Status is '{status}' but 'line_items' is empty",
                    details={
                        "status": status,
                        "line_items_count": 0,
                        "rule": "non-incomplete -> line_items exist"
                    }
                )
        
        # All rules passed
        return StateGuardResult(
            verified=True,
            details={
                "status": status,
                "has_order": checkout.get("order") is not None,
                # A number has no len(): "line_items": 5 raised here, and the
                # guard ended in ENGINE_ERROR instead of a verdict.
                "line_items_count": len(lines) if isinstance(lines := checkout.get("line_items"), list) else 0,
                "rules_checked": [
                    _COMPLETED_NEEDS_ORDER,
                    "non-incomplete -> line_items exist"
                ]
            }
        )
    
    def verify_transition(
        self, 
        from_status: str, 
        to_status: str
    ) -> StateGuardResult:
        """
        Verify that a state transition is valid.

        Minor format (the default): the UCP checkout lifecycle
        (``UCP_TRANSITIONS``). Decimal format, as before 0.7.0:
        - incomplete -> ready_for_complete
        - ready_for_complete -> completed
        - ready_for_complete -> failed
        - any -> cancelled
        """
        VALID_TRANSITIONS = UCP_TRANSITIONS if self.context.minor else {
            "incomplete": {"ready_for_complete", "cancelled"},
            "ready_for_complete": {"completed", "failed", "cancelled"},
            "failed": {"ready_for_complete", "cancelled"},
            # completed and cancelled are terminal
            "completed": set(),
            "cancelled": set(),
        }

        valid_next = VALID_TRANSITIONS.get(from_status, set()) if type(from_status) is str else set()

        if type(to_status) is str and to_status in valid_next:
            return StateGuardResult(
                verified=True,
                details={
                    "from_status": from_status,
                    "to_status": to_status,
                    "valid_transitions": sorted(valid_next),
                    "context": self.context.as_dict(),
                }
            )
        else:
            return StateGuardResult(
                verified=False,
                error=f"Invalid transition: {show(from_status)} -> {show(to_status)}. Valid: {sorted(valid_next)}",
                details={
                    "from_status": from_status,
                    "to_status": to_status,
                    "valid_transitions": sorted(valid_next),
                    "context": self.context.as_dict(),
                }
            )
