"""Tests for Money Guard - Mathematical verification."""

from decimal import Decimal

import pytest

from qwed_ucp.guards.money import MoneyGuard


class TestMoneyGuardBasic:
    """Basic tests for Money Guard."""
    
    def test_valid_totals(self):
        """Test that valid totals pass verification."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "tax", "amount": 8.25},
                {"type": "total", "amount": 108.25}
            ],
            "tax_rate": 0.0825,
        }
        
        result = guard.verify(checkout)
        assert result.verified is True
        assert result.error is None
    
    def test_invalid_totals(self):
        """Test that semantically unproven monetary totals fail closed."""
        guard = MoneyGuard(amount_format="decimal")
        
        # $10 Tax Error - the classic AI mistake
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "tax", "amount": 10.00},  # WRONG - should be 8.25
                {"type": "total", "amount": 110.00}  # Math is internally consistent but wrong
            ]
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "semantic proof" in result.error.lower()
    
    def test_math_mismatch(self):
        """Test that math mismatches are caught."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "tax", "amount": 8.25},
                {"type": "total", "amount": 120.00}  # WRONG - should be 108.25
            ],
            "tax_rate": 0.0825,
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "mismatch" in result.error.lower()
    
    def test_missing_totals(self):
        """Test that missing totals array fails."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {"currency": "USD"}
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert "missing" in result.error.lower()
    
    def test_missing_total_type(self):
        """Test that missing total type fails."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00}
                # No "total" type
            ]
        }
        
        result = guard.verify(checkout)
        assert result.verified is False


class TestMoneyGuardPrecision:
    """Test decimal precision handling."""
    
    def test_floating_point_precision(self):
        """Test that floating point errors don't cause false negatives."""
        guard = MoneyGuard(amount_format="decimal")
        
        # These values would fail with naive float comparison
        # 0.1 + 0.2 != 0.3 in floating point
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 0.10},
                {"type": "fee", "amount": 0.20},
                {"type": "total", "amount": 0.30}
            ],
            "fees": [{"amount": 0.10}, {"amount": 0.10}],
        }
        
        result = guard.verify(checkout)
        assert result.verified is True
    
    def test_amount_finer_than_a_cent_is_refused(self):
        """A claimed amount is not rounded: 33.333333 is not a payable amount (#50)."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 33.333333},
                {"type": "tax", "amount": 2.75},
                {"type": "total", "amount": 36.08}
            ],
            "tax_rate": 0.0825,
        }
        
        result = guard.verify(checkout)
        assert result.verified is False
        assert result.details["too_precise"] == ["subtotal"]


class TestMoneyGuardFullFormula:
    """Test full UCP total formula: Total = Subtotal - Discount + Fulfillment + Tax + Fee"""
    
    def test_full_formula_valid(self):
        """Test full formula with all components."""
        guard = MoneyGuard(amount_format="decimal")
        
        # Subtotal - Discount + Fulfillment + Tax + Fee = Total
        # 100.00 - 10.00 + 5.00 + 7.43 + 2.00 = 104.43
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "discount", "amount": 10.00},
                {"type": "fulfillment", "amount": 5.00},
                {"type": "tax", "amount": 7.43},
                {"type": "fee", "amount": 2.00},
                {"type": "total", "amount": 104.43}
            ],
            "discount_rate": 0.10,
            "shipping": [{"method": "delivery", "amount": 5.00}],
            "tax_rate": 0.0743,
            "tax_basis": "subtotal",
            "fees": [{"type": "service_fee", "amount": 2.00}],
        }
        
        result = guard.verify(checkout)
        assert result.verified is True

    def test_optional_components_require_semantic_basis(self):
        """Optional monetary components must have explicit basis fields."""
        guard = MoneyGuard(amount_format="decimal")

        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "discount", "amount": 10.00},
                {"type": "total", "amount": 90.00}
            ]
        }

        result = guard.verify(checkout)
        assert result.verified is False
        assert result.details["unproven_types"] == ["discount"]
    
    def test_full_formula_invalid(self):
        """Test full formula with wrong total."""
        guard = MoneyGuard(amount_format="decimal")
        
        checkout = {
            "totals": [
                {"type": "subtotal", "amount": 100.00},
                {"type": "discount", "amount": 10.00},
                {"type": "fulfillment", "amount": 5.00},
                {"type": "tax", "amount": 7.43},
                {"type": "fee", "amount": 2.00},
                {"type": "total", "amount": 110.00}  # WRONG
            ],
            "discount_rate": 0.10,
            "shipping": [{"method": "delivery", "amount": 5.00}],
            "tax_rate": 0.0743,
            "tax_basis": "subtotal",
            "fees": [{"type": "service_fee", "amount": 2.00}],
        }
        
        result = guard.verify(checkout)
        assert result.verified is False


class TestMoneyGuardTaxRate:
    """Test tax rate verification."""
    
    def test_tax_rate_correct(self):
        """Test correct tax rate calculation."""
        guard = MoneyGuard(amount_format="decimal")
        
        subtotal = Decimal("100.00")
        tax = Decimal("8.25")
        rate = Decimal("0.0825")  # 8.25%
        
        result = guard.verify_tax_rate(subtotal, tax, rate)
        assert result.verified is True
    
    def test_tax_rate_incorrect(self):
        """Test incorrect tax rate calculation - THE $10 TAX ERROR."""
        guard = MoneyGuard(amount_format="decimal")
        
        subtotal = Decimal("100.00")
        tax = Decimal("10.00")  # WRONG - AI hallucinated 10%
        rate = Decimal("0.0825")  # 8.25%
        
        result = guard.verify_tax_rate(subtotal, tax, rate)
        assert result.verified is False
        assert "1.75" in str(result.details.get("difference", ""))  # 10 - 8.25 = 1.75


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
