"""Demo: The $10 Tax Error

This demo shows how QWED-UCP catches a common AI mistake:
An AI agent calculates 10% tax instead of 8.25%, costing the business money.
"""

from decimal import Decimal

# Add parent to path for development
import sys
sys.path.insert(0, str(__file__).replace("demo/tax_error_demo.py", "src"))

from qwed_ucp.guards.money import MoneyGuard
from qwed_ucp.types import TrustStatus


def main():
    print("=" * 60)
    print("QWED-UCP Demo: The $10 Tax Error")
    print("=" * 60)
    print()
    
    guard = MoneyGuard()
    
    # Scenario: AI agent creates checkout for $100 item
    # Tax rate is 8.25% but AI hallucinates 10%
    
    print("📦 Scenario: Customer buying $100 item")
    print("   Tax rate: 8.25%")
    print("   Correct tax: $8.25")
    print("   Correct total: $108.25")
    print()
    
    # AI-generated checkout (WITH ERROR). UCP amounts are minor units:
    # 10000 is $100.00.
    ai_checkout = {
        "ucp": {"version": "2026-08-25"},
        "currency": "USD",
        "status": "ready_for_complete",
        "totals": [
            {"type": "subtotal", "amount": 10000},
            {"type": "tax", "amount": 1000},      # WRONG! AI said 10%
            {"type": "total", "amount": 11000}    # Consistent with wrong tax
        ],
        "line_items": [{"id": "li-1", "item": {"id": "product-1", "price": 10000}, "quantity": 1}]
    }
    
    print("🤖 AI Agent Generated Checkout:")
    print(f"   Subtotal: ${ai_checkout['totals'][0]['amount'] / 100:.2f}")
    print(f"   Tax:      ${ai_checkout['totals'][1]['amount'] / 100:.2f} (AI calculated)")
    print(f"   Total:    ${ai_checkout['totals'][2]['amount'] / 100:.2f}")
    print()
    
    # Check 1: Internal math consistency
    print("🔍 Check 1: Internal Math Consistency")
    result = guard.verify(ai_checkout)
    if result.verified:
        print("   ✅ Math is internally consistent (100 + 10 = 110)")
    elif result.status == TrustStatus.UNVERIFIABLE:
        # The totals add up, but the checkout gives no tax rate to check the
        # tax against, so the guard cannot vouch for it.
        print("   ⚠️  Totals add up (100 + 10 = 110), but the tax cannot be checked:")
        print(f"      {result.error}")
    else:
        print(f"   ❌ Math error: {result.error}")
    print()
    
    # Check 2: Tax rate verification
    print("🔍 Check 2: Tax Rate Verification (8.25%)")
    tax_result = guard.verify_tax_rate(
        subtotal=Decimal(10000),   # minor units, as the checkout
        tax_amount=Decimal(1000),  # What AI claimed
        expected_rate=Decimal("0.0825")  # Actual rate
    )
    
    if tax_result.verified:
        print("   ✅ Tax rate is correct")
    else:
        print(f"   ❌ TAX ERROR CAUGHT!")
        print(f"      {tax_result.error}")
        print(f"      Expected tax: ${Decimal(tax_result.details['expected_tax']) / 100:.2f}")
        print(f"      AI's tax:     ${Decimal(tax_result.details['claimed_tax']) / 100:.2f}")
        print(f"      Difference:   ${Decimal(tax_result.details['difference']) / 100:.2f}")
    print()
    
    # Calculate business impact
    print("=" * 60)
    print("💰 BUSINESS IMPACT")
    print("=" * 60)
    overcharge = Decimal("10.00") - Decimal("8.25")
    print(f"   Per transaction overcharge: ${overcharge}")
    print(f"   At 1,000 transactions/day: ${overcharge * 1000}/day")
    print(f"   Per year (365 days): ${overcharge * 1000 * 365}")
    print()
    print("   ⚠️  This could result in:")
    print("      - Customer complaints")
    print("      - Refund demands")
    print("      - Legal liability")
    print()
    
    print("=" * 60)
    print("✅ QWED-UCP PROTECTED YOUR BUSINESS")
    print("=" * 60)
    print("   By verifying transactions BEFORE payment,")
    print("   QWED-UCP catches AI math errors and prevents losses.")
    print()


if __name__ == "__main__":
    main()
