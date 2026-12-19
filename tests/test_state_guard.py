"""Tests for State Guard - Checkout state machine logic."""

import pytest

from qwed_ucp.guards.state import StateGuard


class TestStateGuardBasic:
    """Basic tests for State Guard."""
    
    def test_valid_incomplete(self):
        """Test incomplete status passes."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "incomplete",
            "line_items": []
        }
        
        result = guard.verify(checkout)
        assert result.verified is True
    
    def test_valid_ready_for_complete(self):
        """Test ready_for_complete with line items passes."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "ready_for_complete",
            "line_items": [{"id": "item-1", "quantity": 1}]
        }
        
        result = guard.verify(checkout)
        assert result.verified is True
    
    def test_valid_completed(self):
        """Test completed with order passes."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "completed",
            "line_items": [{"id": "item-1"}],
            "order": {"id": "order-123", "status": "confirmed"}
        }
        
        result = guard.verify(checkout)
        assert result.verified is True


class TestStateGuardRules:
    """Test state machine rules."""
    
    def test_completed_without_order_fails(self):
        """Test that completed status without order fails."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "completed",
            "line_items": [{"id": "item-1"}]
            # Missing "order" object
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "order" in result.error.lower()
    
    def test_ready_without_items_fails(self):
        """Test that ready_for_complete without line items fails."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "ready_for_complete",
            "line_items": []  # Empty
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "line_items" in result.error.lower()
    
    def test_invalid_status(self):
        """Test invalid status is rejected."""
        guard = StateGuard(amount_format="decimal")
        
        checkout = {
            "status": "magic_completed",  # Invalid
            "line_items": [{"id": "item-1"}]
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "invalid status" in result.error.lower()


class TestStateGuardTransitions:
    """Test state transitions."""
    
    def test_valid_transition_to_ready(self):
        """Test valid transition from incomplete to ready."""
        guard = StateGuard(amount_format="decimal")
        
        result = guard.verify_transition("incomplete", "ready_for_complete")
        assert result.verified is True
    
    def test_valid_transition_to_completed(self):
        """Test valid transition from ready to completed."""
        guard = StateGuard(amount_format="decimal")
        
        result = guard.verify_transition("ready_for_complete", "completed")
        assert result.verified is True
    
    def test_invalid_transition_skip(self):
        """Test invalid transition (skipping ready)."""
        guard = StateGuard(amount_format="decimal")
        
        result = guard.verify_transition("incomplete", "completed")
        assert result.verified is False
    
    def test_transition_from_completed(self):
        """Test that completed is terminal."""
        guard = StateGuard(amount_format="decimal")
        
        result = guard.verify_transition("completed", "incomplete")
        assert result.verified is False


class TestStateGuardMinor:
    """The same rules in the default (minor) format: the UCP statuses."""

    @pytest.mark.parametrize("checkout", [
        {"status": "incomplete", "line_items": []},
        {"status": "ready_for_complete", "line_items": [{"id": "item-1", "quantity": 1}]},
        {"status": "completed", "line_items": [{"id": "item-1"}], "order": {"id": "order-123"}},
        {"status": "requires_escalation", "continue_url": "https://shop.example/c/1"},
        {"status": "complete_in_progress", "line_items": [{"id": "item-1"}]},
        {"status": "canceled"},
    ])
    def test_valid_checkouts(self, checkout):
        assert StateGuard().verify(checkout).verified is True

    @pytest.mark.parametrize("checkout,word", [
        ({"status": "completed", "line_items": [{"id": "item-1"}]}, "order"),
        ({"status": "ready_for_complete", "line_items": []}, "line_items"),
        ({"status": "magic_completed", "line_items": [{"id": "item-1"}]}, "invalid status"),
        ({"status": "cancelled"}, "invalid status"),
        ({"status": "failed"}, "invalid status"),
        ({"status": "requires_escalation"}, "continue_url"),
        ({"status": "complete_in_progress", "line_items": [{"id": "i"}], "order": {"id": "o"}}, "order"),
    ])
    def test_invalid_checkouts(self, checkout, word):
        result = StateGuard().verify(checkout)
        assert result.verified is False
        assert word in result.error.lower()

    @pytest.mark.parametrize("pair,verified", [
        (("incomplete", "ready_for_complete"), True),
        (("ready_for_complete", "complete_in_progress"), True),
        (("complete_in_progress", "completed"), True),
        (("completed", "incomplete"), False),
        (("canceled", "incomplete"), False),
    ])
    def test_transitions(self, pair, verified):
        assert StateGuard().verify_transition(*pair).verified is verified


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
