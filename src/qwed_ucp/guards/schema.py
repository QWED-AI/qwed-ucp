"""Schema Guard - Verifies UCP JSON schema compliance.

Validates that checkout objects conform to UCP specification:
- Required fields are present
- Data types are correct
- Enums contain valid values
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.guards._money import MAX_SAFE_INTEGER, show_text, to_minor
from qwed_ucp.guards.state import UCP_STATUSES
from qwed_ucp.types import TrustStatus, reconcile_trust_status, writable

try:
    import jsonschema
    HAS_JSONSCHEMA = True
except ImportError:
    HAS_JSONSCHEMA = False


@dataclass
class SchemaGuardResult:
    """Result from Schema Guard verification."""
    
    verified: bool = False
    error: str | None = None
    details: dict = field(default_factory=dict)
    status: TrustStatus | None = None

    def __post_init__(self):
        self.verified, self.status = reconcile_trust_status(self.verified, self.status)
        self.details = writable(self.details)


_SCHEMA_KEY = "$schema"
_DRAFT_07 = "http://json-schema.org/draft-07/schema#"

# Minimal checkout schema (subset of UCP spec)
# Full schema available at: https://github.com/Universal-Commerce-Protocol/ucp
CHECKOUT_SCHEMA = {
    _SCHEMA_KEY: _DRAFT_07,
    "type": "object",
    "required": ["currency"],
    "properties": {
        "currency": {
            "type": "string",
            "description": "ISO 4217 currency code",
            # maxLength too: Python's re.search lets "$" match before a
            # final newline, so the pattern alone admits "USD\n".
            "pattern": "^[A-Z]{3}$",
            "maxLength": 3,
        },
        "status": {
            "type": "string",
            "enum": ["incomplete", "ready_for_complete", "completed", "failed", "cancelled"]
        },
        "totals": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["type", "amount"],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["subtotal", "tax", "fulfillment", "discount", "fee", "total"]
                    },
                    "amount": {
                        "type": "number",
                        "minimum": 0
                    }
                }
            }
        },
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {"type": "string"},
                    "quantity": {"type": "integer", "minimum": 1},
                    "price": {"type": "number", "minimum": 0}
                }
            }
        },
        "order": {
            "type": ["object", "null"],
            "properties": {
                "id": {"type": "string"},
                "status": {"type": "string"}
            }
        }
    }
}


_UCP_INTEGER = {"type": "integer", "minimum": -MAX_SAFE_INTEGER, "maximum": MAX_SAFE_INTEGER}

# The money-relevant subset of the UCP 2026-08-25 checkout schema, used in
# the minor format: amounts are integers in minor units. Validating against
# the specification's full JSON Schema is a follow-up.
UCP_CHECKOUT_SCHEMA = {
    _SCHEMA_KEY: _DRAFT_07,
    "type": "object",
    "required": ["currency", "line_items"],
    "properties": {
        "currency": {
            "type": "string",
            "description": "ISO 4217 currency code",
            # maxLength too: Python's re.search lets "$" match before a
            # final newline, so the pattern alone admits "USD\n".
            "pattern": "^[A-Z]{3}$",
            "maxLength": 3,
        },
        "status": {"type": "string", "enum": list(UCP_STATUSES)},
        "totals": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["type", "amount"],
                "properties": {
                    "type": {"type": "string"},
                    "amount": _UCP_INTEGER,
                }
            }
        },
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "quantity": {**_UCP_INTEGER, "minimum": 1},
                    "item": {
                        "type": "object",
                        "properties": {"price": {**_UCP_INTEGER, "minimum": 0}},
                    },
                }
            }
        },
    }
}


def _at_least(value: object, low: int) -> bool:
    number = to_minor(value)
    return number is not None and number >= low


def _line_errors(i: int, line: object) -> list[str]:
    """What UCP_CHECKOUT_SCHEMA says of one line item. A key that is present
    must hold a valid value: "item": null is not an object."""
    if not isinstance(line, dict):
        return [f"line_items[{i}] must be an object"]
    errors = []
    if "quantity" in line and not _at_least(line["quantity"], 1):
        errors.append(f"line_items[{i}].quantity must be an integer from 1 to {MAX_SAFE_INTEGER}")
    if "item" not in line:
        return errors
    item = line["item"]
    if not isinstance(item, dict):
        errors.append(f"line_items[{i}].item must be an object")
    elif "price" in item and not _at_least(item["price"], 0):
        errors.append(f"line_items[{i}].item.price must be an integer from 0 to {MAX_SAFE_INTEGER}")
    return errors


def _minor_amount_errors(checkout: dict[str, Any]) -> list[str]:
    """What UCP_CHECKOUT_SCHEMA says of amounts, for the manual fallback."""
    totals = checkout.get("totals")
    errors = [f"totals[{i}].amount must be an integer within ±{MAX_SAFE_INTEGER}"
              for i, entry in enumerate(totals if isinstance(totals, list) else [])
              if isinstance(entry, dict) and "amount" in entry and to_minor(entry["amount"]) is None]
    if "line_items" not in checkout:
        return errors
    lines = checkout["line_items"]
    if not isinstance(lines, list):
        return [*errors, f"'line_items' must be an array, got {type(lines).__name__}"]
    for i, line in enumerate(lines):
        errors.extend(_line_errors(i, line))
    return errors


class SchemaGuard:
    """
    Verify UCP schema compliance.
    
    Validates checkout objects against the UCP JSON schema specification.
    Uses jsonschema library for validation if available, falls back to
    manual validation for required fields.
    """
    
    def __init__(
        self,
        schema: dict | None = None,
        context: ReadingContext | None = None,
        *,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """
        Initialize Schema Guard.
        
        Args:
            schema: Optional custom schema. Defaults to the money-relevant
                subset of the UCP checkout schema in the minor format, and
                to the pre-0.7.0 schema in the decimal format.
            context, amount_format, spec_version, rounding_mode: as for
                ``MoneyGuard``
        """
        self.context = make_context(
            context, amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)
        self.schema = schema or (UCP_CHECKOUT_SCHEMA if self.context.minor else CHECKOUT_SCHEMA)
    
    def verify(self, checkout: dict[str, Any]) -> SchemaGuardResult:
        """
        Verify checkout against UCP schema.
        
        Args:
            checkout: UCP checkout object to validate
            
        Returns:
            SchemaGuardResult with validation status
        """
        if HAS_JSONSCHEMA:
            result = self._verify_with_jsonschema(checkout)
        else:
            result = self._verify_manual(checkout)
        result.details["context"] = self.context.as_dict()
        return result
    
    def _verify_with_jsonschema(self, checkout: dict[str, Any]) -> SchemaGuardResult:
        """Verify using jsonschema library."""
        try:
            jsonschema.validate(checkout, self.schema)
            return SchemaGuardResult(
                verified=True,
                details={
                    "validation_method": "jsonschema",
                    "schema_version": self.schema.get(_SCHEMA_KEY, "unknown")
                }
            )
        except jsonschema.ValidationError as e:
            return SchemaGuardResult(
                verified=False,
                error=f"Schema validation failed: {e.message}",
                details={
                    "validation_method": "jsonschema",
                    "path": list(e.path),
                    "validator": e.validator,
                    "message": e.message
                }
            )
        except jsonschema.SchemaError as e:
            return SchemaGuardResult(
                verified=False,
                error=f"Invalid schema: {e.message}",
                details={"validation_method": "jsonschema", "schema_error": True}
            )
        except ValueError:
            # jsonschema writes the offending value into its message, and
            # repr() refuses an int of more than 4300 digits.
            return SchemaGuardResult(
                verified=False,
                error="Schema validation failed: a value is too large to show",
                details={"validation_method": "jsonschema"}
            )
    
    def _verify_manual(self, checkout: dict[str, Any]) -> SchemaGuardResult:
        """Fallback manual validation for required fields."""
        errors = []
        
        # Check required fields
        required = self.schema.get("required", [])
        for field_name in required:
            if field_name not in checkout:
                errors.append(f"Missing required field: '{field_name}'")
        
        # Check currency format if present
        # Present is enough: "currency": null is not a code either.
        currency = checkout.get("currency")
        if "currency" in checkout:
            if not isinstance(currency, str) or re.fullmatch("[A-Z]{3}", currency) is None:
                errors.append(f"Invalid currency format: '{show_text(currency)}' (expected 3-letter ISO code)")
        
        # Check totals format if present
        totals = checkout.get("totals")
        if totals is not None:
            if not isinstance(totals, list):
                errors.append(f"'totals' must be an array, got {type(totals).__name__}")
            else:
                for i, item in enumerate(totals):
                    if not isinstance(item, dict):
                        errors.append(f"totals[{i}] must be an object")
                    elif "type" not in item or "amount" not in item:
                        errors.append(f"totals[{i}] missing 'type' or 'amount'")
        
        # Check status if present
        status = checkout.get("status")
        valid_statuses = self.schema.get("properties", {}).get("status", {}).get("enum")
        if status is not None and valid_statuses is not None and status not in valid_statuses:
            errors.append(f"Invalid status: '{show_text(status)}'")
        if self.schema is UCP_CHECKOUT_SCHEMA:
            errors.extend(_minor_amount_errors(checkout))
        
        if errors:
            return SchemaGuardResult(
                verified=False,
                error="; ".join(errors),
                details={
                    "validation_method": "manual",
                    "errors": errors,
                    "error_count": len(errors)
                }
            )
        else:
            return SchemaGuardResult(
                verified=True,
                details={
                    "validation_method": "manual",
                    "fields_checked": ["currency", "totals", "status"]
                    + (["amounts"] if self.schema is UCP_CHECKOUT_SCHEMA else [])
                }
            )
    
    @classmethod
    def load_schema_from_file(cls, path: str) -> "SchemaGuard":
        """
        Load schema from a JSON file.
        
        Args:
            path: Path to JSON schema file
            
        Returns:
            SchemaGuard instance with loaded schema
        """
        with open(path) as f:
            schema = json.load(f)
        return cls(schema=schema)
