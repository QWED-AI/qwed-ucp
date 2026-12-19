"""Reading checkouts as the UCP specification defines them (minor units).

UCP 2026-08-25 (https://ucp.dev/latest/specification/shopping/checkout/):

* Every amount is a signed integer in the currency's ISO 4217 minor unit,
  within ±(2^53 - 1) (Overview, "Integer range and ingestion").
* ``totals[]`` has exactly one ``subtotal`` and one ``total``; other types
  may repeat (Total, "Repeating Types"). ``discount`` and ``items_discount``
  are negative, ``subtotal``, ``fulfillment``, ``tax`` and ``fee`` are not
  (Total, "Well-Known Types"). A business-defined type carries
  ``display_text``; its sign is its direction.
* An entry's ``lines`` add up to its amount (Total, "Sub-Lines").
* The entries other than ``total`` add up to ``total`` (Total,
  "Verification").
* A line is ``price × quantity × 10^-scale``, rounded once (Checkout,
  "Pricing a line").

The specification has no tax rate, discount rate or tax basis: those, and
``shipping`` and ``fees``, are qwed-ucp inputs from the integrator's own
system. Every discount and charge is worked out again from such a basis; one
with no basis is UNVERIFIABLE, never VERIFIED.

Nothing here repairs a value: a wrong sign, a fraction, text or an
out-of-range number is FAILED, and a type is compared exactly as written.
"""

import re
from decimal import Decimal
from typing import Any, NamedTuple

from qwed_ucp.context import SPEC_VERSIONS, ReadingContext
from qwed_ucp.guards._money import (
    MAX_SAFE_INTEGER,
    exact_mul,
    exact_scaled,
    parse_rate,
    round_money,
    show,
    to_minor,
)
from qwed_ucp.types import TrustStatus

# The well-known total types (Total, "Well-Known Types").
NEGATIVE_TYPES = frozenset({"discount", "items_discount"})
NON_NEGATIVE_TYPES = frozenset({"subtotal", "fulfillment", "tax", "fee"})
WELL_KNOWN_TYPES = NEGATIVE_TYPES | NON_NEGATIVE_TYPES | {"total"}

# The amounts tax may be charged on, by name (qwed-ucp's own input).
TAX_BASES = (
    "subtotal",
    "subtotal_after_discount",
    "subtotal_after_discount_plus_fulfillment",
)

# ASCII digits only: without re.ASCII, \d would also match digits from
# other scripts (Arabic-Indic, fullwidth).
_VERSION = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)

# The largest quantity_unit scale (Overview, "Quantities and units").
MAX_SCALE = 15


class Finding(NamedTuple):
    """A component that is wrong (FAILED) or cannot be checked (UNVERIFIABLE)."""

    status: TrustStatus
    component: str
    message: str


def failed(component: str, message: str) -> Finding:
    return Finding(TrustStatus.FAILED, component, message)


def unverifiable(component: str, message: str) -> Finding:
    return Finding(TrustStatus.UNVERIFIABLE, component, message)


def _given(mapping: Any, key: str) -> bool:
    return isinstance(mapping, dict) and mapping.get(key) is not None


def _show(value: object) -> str:
    """A caller's value in a message, cut short (see ``show``)."""
    return show(value)


# --- version ---------------------------------------------------------------

def version_finding(checkout: dict[str, Any], context: ReadingContext) -> Finding | None:
    """Whether the payload's ``ucp.version`` can be read in this context.

    Minor format: the payload must declare the configured version. An absent
    ``ucp`` or ``ucp.version`` (``null`` counts as absent) is UNVERIFIABLE,
    as an unsupported version or one that differs from the configured
    version is: there is no version to read the amounts against. A malformed
    one is FAILED. Decimal format: a payload that declares any UCP version is
    UNVERIFIABLE, because a UCP payload's amounts are minor units.
    """
    ucp = checkout.get("ucp")
    if not context.minor:
        if isinstance(ucp, dict) and ucp.get("version") is not None:
            return unverifiable(
                "version",
                f"payload declares UCP version {_show(ucp['version'])}; amounts in the decimal "
                "format follow no UCP version (use amount_format='minor')",
            )
        return None
    if ucp is not None and not isinstance(ucp, dict):
        return failed("version", "ucp must be an object")
    version = ucp.get("version") if ucp is not None else None
    if version is None:
        return unverifiable(
            "version", f"payload declares no ucp.version; this verifier reads UCP {context.spec_version}")
    if type(version) is not str or not _VERSION.fullmatch(version):
        return failed("version", f"ucp.version {_show(version)} is not a YYYY-MM-DD version")
    if version not in SPEC_VERSIONS:
        return unverifiable(
            "version", f"UCP version {version} is not supported (supported: {', '.join(SPEC_VERSIONS)})")
    if version != context.spec_version:
        return unverifiable(
            "version", f"payload declares UCP version {version}, but this verifier reads {context.spec_version}")
    return None


# --- totals ----------------------------------------------------------------

class Entry(NamedTuple):
    type: str
    amount: int


def _amount_error(label: str, value: object) -> str:
    return f"{label}: amount {_show(value)} is not an integer within ±{MAX_SAFE_INTEGER}"


def _sign_error(label: str, total_type: str, amount: int) -> str | None:
    if total_type in NEGATIVE_TYPES and amount >= 0:
        return f"{label}: {total_type} must be negative, got {amount}"
    if total_type in NON_NEGATIVE_TYPES and amount < 0:
        return f"{label}: {total_type} cannot be negative, got {amount}"
    if total_type == "total" and amount < 0:
        return f"{label}: total cannot be negative, got {amount}"
    return None


def _lines_error(label: str, entry: dict[str, Any], amount: int) -> str | None:
    """An entry's sub-lines must be {display_text, amount} adding up to it."""
    lines = entry.get("lines")
    if lines is None:
        return None
    if not isinstance(lines, list):
        return f"{label}.lines must be a list"
    line_sum = 0
    for i, line in enumerate(lines):
        if not isinstance(line, dict) or type(line.get("display_text")) is not str:
            return f"{label}.lines[{i}] must be an object with a text display_text"
        line_amount = to_minor(line.get("amount"))
        if line_amount is None:
            return _amount_error(f"{label}.lines[{i}]", line.get("amount"))
        line_sum += line_amount
    if line_sum != amount:
        return f"{label}.lines add up to {line_sum}, but the entry is {amount}"
    return None


def _entry_problem(where: str, entry: dict[str, Any], total_type: str, amount: int) -> str | None:
    """An entry's sign, display_text and sub-lines: why it is refused, or None."""
    problem = _sign_error(where, total_type, amount)
    if problem:
        return problem
    display_text = entry.get("display_text")
    if display_text is not None and type(display_text) is not str:
        return f"{where}: display_text must be text"
    if total_type not in WELL_KNOWN_TYPES and display_text is None:
        return f"{where}: a business-defined type needs display_text"
    return _lines_error(where, entry, amount)


def _read_entry(entry: object, where: str) -> tuple[Entry | None, str | None]:
    """One entry of a ``totals`` array: (entry, None) or (None, why it is refused)."""
    if not isinstance(entry, dict) or type(entry.get("type")) is not str:
        return None, f"{where} must be an object with a text type"
    total_type = entry["type"]
    where = f"{where} ({_show(total_type)})"
    amount = to_minor(entry.get("amount"))
    if amount is None:
        return None, _amount_error(where, entry.get("amount"))
    problem = _entry_problem(where, entry, total_type, amount)
    if problem:
        return None, problem
    return Entry(total_type, amount), None


def read_entries(entries: object, label: str, *, checkout_level: bool) -> tuple[list[Entry], str | None]:
    """Read a ``totals`` array: (entries, None) or ([], why it is refused).

    At checkout level the array may not be empty. At both levels a
    business-defined type needs ``display_text`` and every entry's ``lines``
    must add up to it.
    """
    if not isinstance(entries, list) or (checkout_level and not entries):
        return [], f"{label} must be a {'non-empty ' if checkout_level else ''}list"
    read = []
    for i, entry in enumerate(entries):
        checked, problem = _read_entry(entry, f"{label}[{i}]")
        if problem:
            return [], problem
        read.append(checked)
    return read, None


def count_of(entries: list[Entry], total_type: str) -> int:
    return sum(1 for e in entries if e.type == total_type)


def sum_of(entries: list[Entry], total_type: str) -> int:
    return sum(e.amount for e in entries if e.type == total_type)


# --- bases -----------------------------------------------------------------

def _round(product: Decimal, context: ReadingContext) -> int:
    return int(round_money(product, 0, context.rounding_mode))


def _itemised(value: object, label: str) -> tuple[list[int] | None, Finding | None, bool]:
    """Amounts from a list of {"amount"} objects, or one such object.

    Returns (amounts, problem, given): ``given`` is False when the value is
    not an itemised list at all (an object with no "amount").
    """
    if isinstance(value, dict):
        if "amount" not in value:
            return None, None, False
        value = [value]
    if not isinstance(value, list):
        return None, failed(label, f"{label} must be a list of objects with an amount"), True
    amounts = []
    for i, entry in enumerate(value):
        raw = entry.get("amount") if isinstance(entry, dict) else None
        amount = to_minor(raw)
        if amount is None:
            return None, failed(label, _amount_error(f"{label}[{i}]", raw)), True
        if amount < 0:
            return None, failed(label, f"{label}[{i}]: amount {amount} is negative"), True
        amounts.append(amount)
    return amounts, None, True


def _check_itemised(checkout: dict[str, Any], component: str, field: str, claimed: int) -> list[Finding]:
    """Fulfillment and fee: the integrator's itemised amounts add up to the claim."""
    given = False
    if _given(checkout, field):
        amounts, problem, given = _itemised(checkout[field], field)
        if problem:
            return [Finding(problem.status, component, problem.message)]
        if given and sum(amounts) != claimed:
            return [failed(component, f"{field} add up to {sum(amounts)}, but {component} is {claimed}")]
    if not given and claimed != 0:
        return [unverifiable(component, f"{component} {claimed} has no itemised '{field}' amounts")]
    return []


class _Applied(NamedTuple):
    discount_side: int
    items_side: int
    total: int
    # False when an entry's allocations point both to line items and
    # elsewhere, or to a path whose target cannot be placed.
    split: bool


# The first segment of an RFC 9535 JSONPath query: a member name in dot
# notation, or one quoted name in brackets ($.line_items, $['line_items'],
# $["line_items"]). Anything else there (a wildcard, a union, an index, a
# filter, descendants, an escape) is not read. ASCII only: without re.ASCII,
# \w would also match letters from other scripts.
_DOT_SEGMENT = re.compile(r"\$\.([A-Za-z_]\w*)", re.ASCII)
_BRACKET_SEGMENT = re.compile(r"\$\[[ \t\n\r]*('[^'\\]*'|\"[^\"\\]*\")[ \t\n\r]*\]")
# After line_items: every line ([*] or .*), or one line by its index (an
# RFC 9535 index: no sign, no leading zero), then a path inside that line.
_ALL_LINES = re.compile(r"(?:\[[ \t\n\r]*\*[ \t\n\r]*\]|\.\*)(?=[.\[]|\Z)")
_ONE_LINE = re.compile(r"\[[ \t\n\r]*(0|[1-9]\d*)[ \t\n\r]*\](?=[.\[]|\Z)", re.ASCII)
# Inside a line, one step at a time: a member name (dot or quoted), an index
# or a wildcard. Anything else (a filter, a slice, a union, a stray
# character) is not read.
_IN_LINE_STEPS = (
    re.compile(r"\.(?:[A-Za-z_]\w*|\*)", re.ASCII),
    re.compile(r"\[[ \t\n\r]*(?:'[^'\\]*'|\"[^\"\\]*\")[ \t\n\r]*\]"),
    re.compile(r"\[[ \t\n\r]*(?:\*|0|[1-9]\d*)[ \t\n\r]*\]", re.ASCII),
)


def _in_line(path: str, pos: int) -> bool:
    """True if path[pos:] is only steps of _IN_LINE_STEPS."""
    while pos < len(path):
        step = next((m for m in (r.match(path, pos) for r in _IN_LINE_STEPS) if m), None)
        if step is None:
            return False
        pos = step.end()
    return True


def _line_items_target(rest: str, line_count: int) -> str:
    """allocation_target for a path on line_items, from what follows it."""
    if not rest:
        return "lines" if line_count else "none"
    lines = _ALL_LINES.match(rest) or _ONE_LINE.match(rest)
    if not lines or not _in_line(rest, lines.end()):
        return "unknown"
    if lines.re is _ALL_LINES:
        target = "lines" if line_count else "none"
    else:
        # Compared as text first: int() refuses more than 4300 digits, and
        # an index longer than the line count is past the last line anyway.
        digits = lines.group(1)
        selected = len(digits) <= len(str(line_count)) and int(digits) < line_count
        target = "lines" if selected else "none"
    # A path into a line (a member or index inside it) is not resolved
    # against the line, so whether it selects anything is not known. A path
    # into a line that does not exist selects nothing.
    if target == "lines" and lines.end() < len(rest):
        return "unknown"
    return target


def allocation_target(path: str, line_count: int) -> str:
    """Where an allocation path points: "lines", "none", "other", "unknown" or "invalid".

    "lines" when the path selects line items, however the first segment is
    spelled: all of them (``$.line_items``, ``[*]``) or one by an index below
    ``line_count``; "none" when such a path selects no line (an index past
    the last line, or no lines at all); "other" for any other member of the
    checkout (or the checkout itself); "unknown" when the path is not one of
    these shapes (a wildcard or union first, a filter, a slice, a negative
    index, a path into a line, which is not resolved against it); "invalid"
    when it is not a JSONPath query.
    """
    if not path.startswith("$"):
        return "invalid"
    if path == "$":
        return "other"
    dot = _DOT_SEGMENT.match(path)
    match = dot or _BRACKET_SEGMENT.match(path)
    if not match:
        return "unknown"
    rest = path[match.end():]
    if rest and rest[0] not in ".[":
        return "unknown"
    name = match.group(1) if dot else match.group(1)[1:-1]
    if name != "line_items":
        return "other"
    return _line_items_target(rest, line_count)


def _read_allocation(where: str, allocation: object, line_count: int) -> tuple[int, str, Finding | None]:
    """One allocation: (share, target, None), or (0, "", why it is refused).

    The target is "lines", "other" or "unknown" (see ``allocation_target``);
    a path that is not a query, or that selects no line, is refused.
    """
    path = allocation.get("path") if isinstance(allocation, dict) else None
    share = to_minor(allocation.get("amount")) if isinstance(allocation, dict) else None
    if type(path) is not str or share is None or share < 0:
        return 0, "", failed("discount", f"{where} needs a text path and an amount of 0 or more")
    target = allocation_target(path, line_count)
    if target == "invalid":
        return 0, "", failed("discount", f"{where}: path {_show(path)} is not a JSONPath query")
    if target == "none":
        return 0, "", failed("discount", f"{where}: path {_show(path)} selects no line item")
    return share, target, None


def _allocations_side(where: str, allocations: object, amount: int, line_count: int) -> tuple[str, Finding | None]:
    """The side an entry's allocations put it on: "items" when all select line
    items, "discount" when none does, "unplaced" when they select both or a
    target that cannot be placed. They add up to the entry's amount."""
    if not isinstance(allocations, list):
        return "", failed("discount", f"{where}.allocations must be a list")
    allocated = 0
    targets = set()
    for j, allocation in enumerate(allocations):
        share, target, problem = _read_allocation(f"{where}.allocations[{j}]", allocation, line_count)
        if problem:
            return "", problem
        allocated += share
        targets.add(target)
    if allocated != amount:
        return "", failed("discount", f"{where}: allocations add up to {allocated}, not {amount}")
    if "unknown" in targets or {"lines", "other"} <= targets:
        return "unplaced", None
    return ("items" if "lines" in targets else "discount"), None


def _read_applied_entry(where: str, entry: object, line_count: int) -> tuple[int, str, Finding | None]:
    """One ``discounts.applied`` entry: (amount, side, None) or (0, "", why it is refused)."""
    raw = entry.get("amount") if isinstance(entry, dict) else None
    amount = to_minor(raw)
    if amount is None:
        return 0, "", failed("discount", _amount_error(where, raw))
    if amount <= 0:
        return 0, "", failed("discount", f"{where}: amount must be positive (a magnitude), got {amount}")
    allocations = entry.get("allocations")
    if allocations is None:
        return amount, "discount", None
    side, problem = _allocations_side(where, allocations, amount, line_count)
    if problem:
        return 0, "", problem
    return amount, side, None


def _read_applied(applied: object, line_count: int) -> tuple[_Applied | None, list[Finding]]:
    """``discounts.applied``: positive magnitudes, split by their allocations.

    An entry whose allocations all point to line items counts towards
    ``items_discount``; one with no allocations, or none to line items,
    towards ``discount`` (Discount extension). Allocations add up to the
    entry's amount. A path is placed by the member it selects, not by its
    spelling (see ``allocation_target``).
    """
    if not isinstance(applied, list):
        return None, [failed("discount", "discounts.applied must be a list")]
    sides = {"discount": 0, "items": 0, "unplaced": 0}
    for i, entry in enumerate(applied):
        amount, side, problem = _read_applied_entry(f"discounts.applied[{i}]", entry, line_count)
        if problem:
            return None, [problem]
        sides[side] += amount
    total = sum(sides.values())
    return _Applied(sides["discount"], sides["items"], total, sides["unplaced"] == 0), []


class _Rollup(NamedTuple):
    known: int  # the lines' items_discount entries, as a magnitude
    complete: bool  # every line has a totals list, so known is the whole sum


def _line_items_discount(index: int, line: object) -> tuple[int | None, Finding | None]:
    """One line's items_discount entries as a magnitude: (magnitude, None),
    (None, None) when the line has no totals list, or (None, why it is refused)."""
    totals = line.get("totals") if isinstance(line, dict) else None
    if not isinstance(totals, list):
        return None, None
    magnitude = 0
    for j, entry in enumerate(totals):
        if not (isinstance(entry, dict) and entry.get("type") == "items_discount"):
            continue
        amount = to_minor(entry.get("amount"))
        if amount is None or amount >= 0:
            return None, failed("items_discount", f"line_items[{index}].totals[{j}]: items_discount must be a negative integer")
        magnitude -= amount
    return magnitude, None


def _line_rollup(checkout: dict[str, Any]) -> tuple[_Rollup | None, list[Finding]]:
    """The line items' own items_discount entries (Discount extension:
    ``totals[type=items_discount]`` equals their sum).

    None when there are no lines. A line without ``totals`` makes the sum
    incomplete; a line with ``totals`` but no ``items_discount`` adds 0. An
    entry that is not a negative integer is FAILED.
    """
    lines = checkout.get("line_items")
    if not isinstance(lines, list) or not lines:
        return None, []
    known, complete = 0, True
    for i, line in enumerate(lines):
        magnitude, problem = _line_items_discount(i, line)
        if problem:
            return None, [problem]
        if magnitude is None:
            complete = False
        else:
            known += magnitude
    return _Rollup(known, complete), []


def _check_discount_rate(checkout: dict[str, Any], subtotal: int, discount: int,
                         context: ReadingContext) -> tuple[list[Finding], bool]:
    """``discount`` against ``discount_rate``: (findings, whether it proves the discount)."""
    if not _given(checkout, "discount_rate"):
        return [], False
    rate = parse_rate(checkout["discount_rate"])
    if rate is None:
        return [unverifiable(
            "discount", f"discount_rate {_show(checkout['discount_rate'])} is not a rate from 0 to 1")], False
    expected = _round(exact_mul(Decimal(subtotal), rate), context)
    if expected != discount:
        return [failed("discount", f"discount at rate {rate} of {subtotal} is {expected}, not {discount}")], True
    return [], True


def _check_applied(checkout: dict[str, Any], discount: int, items: int) -> tuple[list[Finding], bool]:
    """Both discounts against ``discounts.applied``: (findings, whether it proves them)."""
    discounts = checkout.get("discounts")
    if not _given(discounts, "applied"):
        return [], False
    lines = checkout.get("line_items")
    applied, problems = _read_applied(discounts["applied"], len(lines) if isinstance(lines, list) else 0)
    if applied is None:
        return problems, False
    if applied.total != discount + items:
        return [failed(
            "discount", f"discounts.applied add up to {applied.total}, but the discounts are {discount + items}")], False
    if not applied.split:
        return [unverifiable(
            "discount", "discounts.applied has an entry allocated both to line items and elsewhere, "
            "or to a path whose target cannot be placed")], False
    findings = []
    if applied.discount_side != discount:
        findings.append(failed(
            "discount", f"discounts.applied (not on line items) add up to {applied.discount_side}, "
            f"but discount is {discount}"))
    if applied.items_side != items:
        findings.append(failed(
            "items_discount", f"discounts.applied on line items add up to {applied.items_side}, "
            f"but items_discount is {items}"))
    return findings, True


def _check_line_rollup(checkout: dict[str, Any], items: int) -> tuple[list[Finding], bool]:
    """``items_discount`` against the lines' own entries: (findings, whether
    they prove it, which needs every line to have totals)."""
    rollup, problems = _line_rollup(checkout)
    if rollup is None:
        return problems, False
    if rollup.complete and rollup.known != items:
        return [failed(
            "items_discount",
            f"the line items' items_discount add up to {rollup.known}, but items_discount is {items}")], True
    if rollup.known > items:
        return [failed(
            "items_discount",
            f"the line items' items_discount add up to at least {rollup.known}, but items_discount is {items}")], \
            rollup.complete
    return [], rollup.complete


def check_discounts(checkout: dict[str, Any], subtotal: int, discount: int, items: int,
                    context: ReadingContext) -> list[Finding]:
    """``discount`` and ``items_discount`` (as magnitudes) against their bases."""
    if discount + items > subtotal:
        return [failed("discount", f"discounts {discount + items} exceed the subtotal {subtotal}")]
    rate_findings, rate_proven = _check_discount_rate(checkout, subtotal, discount, context)
    applied_findings, applied_proven = _check_applied(checkout, discount, items)
    rollup_findings, rollup_proven = _check_line_rollup(checkout, items)
    findings = rate_findings + applied_findings + rollup_findings
    if discount and not (rate_proven or applied_proven):
        findings.append(unverifiable("discount", f"discount {discount} has no discount_rate or discounts.applied"))
    if items and not (applied_proven or rollup_proven):
        findings.append(unverifiable(
            "items_discount", f"items_discount {items} has no line item discounts or discounts.applied"))
    return findings


def _tax_base(checkout: dict[str, Any], subtotal: int, discounts: int, fulfillment: int,
              fee: int) -> tuple[int | None, Finding | None]:
    if _given(checkout, "tax_basis"):
        name = checkout["tax_basis"]
        if type(name) is not str or name not in TAX_BASES:
            return None, unverifiable("tax", f"tax_basis {_show(name)} is not one of {', '.join(TAX_BASES)}")
    elif discounts == 0 and fulfillment == 0 and fee == 0:
        name = "subtotal"
    else:
        return None, unverifiable("tax", "tax_basis is required when the checkout has a discount, fulfillment or fee")
    if name == "subtotal":
        return subtotal, None
    if name == "subtotal_after_discount":
        return subtotal - discounts, None
    return subtotal - discounts + fulfillment, None


def check_tax(checkout: dict[str, Any], subtotal: int, discounts: int, fulfillment: int, fee: int,
              tax: int, context: ReadingContext) -> list[Finding]:
    sources = [key for key in ("tax_rate", "tax_lines", "tax_breakdown") if _given(checkout, key)]
    if not sources:
        return [unverifiable("tax", f"tax {tax} has no tax_rate or tax_lines to check it against")] if tax else []
    # Without a basis, the rates cannot be checked (UNVERIFIABLE), but the tax
    # lines' shapes, signs and sum still are.
    base, problem = _tax_base(checkout, subtotal, discounts, fulfillment, fee)
    findings = [problem] if problem else []
    if "tax_rate" in sources and base is not None:
        rate = parse_rate(checkout["tax_rate"])
        if rate is None:
            findings.append(unverifiable("tax", f"tax_rate {_show(checkout['tax_rate'])} is not a rate from 0 to 1"))
        else:
            expected = _round(exact_mul(Decimal(base), rate), context)
            if expected != tax:
                findings.append(failed("tax", f"tax at rate {rate} of {base} is {expected}, not {tax}"))
    for key in ("tax_lines", "tax_breakdown"):
        if key in sources:
            findings.extend(_check_tax_lines(key, checkout[key], base, tax, context))
    return findings


def _check_tax_lines(key: str, lines: object, base: int | None, tax: int,
                     context: ReadingContext) -> list[Finding]:
    if not isinstance(lines, list):
        return [failed("tax", f"{key} must be a list of objects with a rate and an amount")]
    # Every line is checked, so a wrong line is reported even beside one
    # whose rate cannot be read.
    findings: list[Finding] = []
    line_sum, summable = 0, True
    for i, line in enumerate(lines):
        if not isinstance(line, dict):
            findings.append(failed("tax", f"{key}[{i}] is not an object with a rate and an amount"))
            summable = False
            continue
        amount = to_minor(line.get("amount"))
        if amount is None or amount < 0:
            findings.append(failed(
                "tax", f"{key}[{i}]: amount {_show(line.get('amount'))} is not an integer of 0 or more"))
            summable = False
            continue
        line_sum += amount
        if base is None:
            continue
        rate = parse_rate(line.get("rate"))
        if rate is None:
            findings.append(unverifiable("tax", f"{key}[{i}] rate {_show(line.get('rate'))} is not a rate from 0 to 1"))
            continue
        expected = _round(exact_mul(Decimal(base), rate), context)
        if expected != amount:
            findings.append(failed("tax", f"{key}[{i}] at rate {rate} of {base} is {expected}, not {amount}"))
    if summable and line_sum != tax:
        findings.append(failed("tax", f"{key} add up to {line_sum}, but tax is {tax}"))
    return findings


class MinorTotals(NamedTuple):
    """The Money Guard's reading of a minor-unit checkout."""

    refusal: Finding | None
    findings: list[Finding]
    expected_total: int
    claimed_total: int
    details: dict[str, Any]


def check_totals(checkout: dict[str, Any], context: ReadingContext,
                 currency_known: bool) -> MinorTotals:
    """Read ``totals``, run the specification's sum check and every basis check."""
    entries, problem = read_entries(checkout.get("totals"), "totals", checkout_level=True)
    if problem:
        return MinorTotals(failed("totals", problem), [], 0, 0, {})
    for required in ("subtotal", "total"):
        if count_of(entries, required) != 1:
            return MinorTotals(failed("totals", f"totals must have exactly one {required}, "
                                                f"found {count_of(entries, required)}"), [], 0, 0, {})
    if not currency_known:
        return MinorTotals(unverifiable("currency", f"Unknown currency code: {_show(checkout.get('currency'))}"),
                           [], 0, 0, {"currency": checkout.get("currency")})

    subtotal = sum_of(entries, "subtotal")
    discount = -sum_of(entries, "discount")
    items = -sum_of(entries, "items_discount")
    fulfillment = sum_of(entries, "fulfillment")
    tax = sum_of(entries, "tax")
    fee = sum_of(entries, "fee")
    claimed_total = sum_of(entries, "total")
    expected_total = sum(e.amount for e in entries if e.type != "total")
    business = [e for e in entries if e.type not in WELL_KNOWN_TYPES]

    findings = [
        *check_discounts(checkout, subtotal, discount, items, context),
        *_check_itemised(checkout, "fulfillment", "shipping", fulfillment),
        *_check_itemised(checkout, "fee", "fees", fee),
        *check_tax(checkout, subtotal, discount + items, fulfillment, fee, tax, context),
        *(unverifiable(e.type, f"{_show(e.type)} {e.amount} is a business-defined type with no basis to check")
          for e in business),
    ]
    details = {
        "subtotal": subtotal,
        "discount": -discount,
        "items_discount": -items,
        "fulfillment": fulfillment,
        "tax": tax,
        "fee": fee,
        "business_defined": [[e.type, e.amount] for e in business],
        "expected_total": expected_total,
        "claimed_total": claimed_total,
        "formula": "sum of every entry except total = total",
    }
    return MinorTotals(None, findings, expected_total, claimed_total, details)


# --- line items -------------------------------------------------------------

class LineCheck(NamedTuple):
    errors: list[str]
    unproven: list[str]
    calculated_subtotal: int | None
    items: list[dict[str, Any]]


def _scale(item: dict[str, Any], where: str, context: ReadingContext) -> tuple[int | None, str | None, str | None]:
    """(scale, error, unproven) from ``item.quantity_unit``."""
    unit = item.get("quantity_unit")
    if unit is None:
        return 0, None, None
    if context.spec_version == "2026-04-08":
        return None, None, f"{where}: quantity_unit is not part of UCP 2026-04-08"
    if not isinstance(unit, dict):
        return None, f"{where}: quantity_unit must be an object", None
    if type(unit.get("unit")) is not str or type(unit.get("display_text")) is not str:
        return None, f"{where}: quantity_unit needs a text unit and display_text", None
    scale = 0 if unit.get("scale") is None else to_minor(unit.get("scale"))
    if scale is None or not 0 <= scale <= MAX_SCALE:
        return None, f"{where}: quantity_unit.scale {_show(unit.get('scale'))} is not an integer from 0 to {MAX_SCALE}", None
    if unit["unit"] == "C62" and scale != 0:
        return None, f"{where}: unit C62 (each) must have scale 0, got {scale}", None
    return scale, None, None


# The line totals the specification's examples carry, and the only ones
# qwed-ucp checks at line level: subtotal (price × quantity), items_discount
# (against the checkout's) and total (their sum). Any other amount in a line's
# totals has no basis here and is UNVERIFIABLE.
_LINE_CHECKED_TYPES = frozenset({"subtotal", "items_discount", "total"})


class _LineTotals(NamedTuple):
    errors: list[str]
    unproven: list[str]


def _line_totals(line: dict[str, Any], where: str, amount: int | None) -> _LineTotals:
    """A line's own totals: their shape, signs, sub-lines and sum always; with
    the line amount (``amount`` not None), the subtotal against it too."""
    if line.get("totals") is None:
        return _LineTotals([], [])
    entries, problem = read_entries(line["totals"], f"{where}.totals", checkout_level=False)
    if problem:
        return _LineTotals([problem], [])
    errors = [f"{where}.totals has more than one {single}"
              for single in ("subtotal", "total") if count_of(entries, single) > 1]
    if errors:
        return _LineTotals(errors, [])
    unproven = [f"{where}.totals: {_show(e.type)} {e.amount} has no basis to check at line level"
                for e in entries if e.type not in _LINE_CHECKED_TYPES]
    if amount is not None and count_of(entries, "subtotal") and sum_of(entries, "subtotal") != amount:
        errors.append(f"{where}: price × quantity is {amount}, but the line subtotal is {sum_of(entries, 'subtotal')}")
    # The line's subtotal is its price × quantity, stated or not; without a
    # price, the stated subtotal (and the total is not checked without one).
    subtotal = amount
    if subtotal is None and count_of(entries, "subtotal"):
        subtotal = sum_of(entries, "subtotal")
    if subtotal is not None and count_of(entries, "total"):
        parts = subtotal + sum(e.amount for e in entries if e.type not in ("subtotal", "total"))
        if parts != sum_of(entries, "total"):
            errors.append(f"{where}: line totals add up to {parts}, but the line total is {sum_of(entries, 'total')}")
    return _LineTotals(errors, unproven)


class _Line(NamedTuple):
    amount: int | None  # None when the line cannot be priced
    errors: list[str]
    unpriced: str | None  # why the line cannot be priced (the subtotal is then not compared)
    unproven: list[str]  # amounts in the line's totals with no basis
    detail: dict


def _price_line(line: dict[str, Any], where: str, context: ReadingContext) -> tuple[int | None, str | None, str | None, dict]:
    """(amount, error, unpriced, detail): price × quantity × 10^-scale, rounded once."""
    # The quantity and quantity_unit are checked first, so a line with no
    # price still reports them.
    item = line.get("item")
    # A missing quantity is 1, as before 0.7.0.
    quantity = 1 if line.get("quantity") is None else to_minor(line.get("quantity"))
    if quantity is None or quantity < 1:
        return None, f"{where}: quantity {_show(line.get('quantity'))} is not an integer of 1 or more", None, {}
    scale, error, unpriced = _scale(item, where, context) if isinstance(item, dict) else (0, None, None)
    if error:
        return None, error, None, {}
    price_raw = item.get("price") if isinstance(item, dict) else None
    if price_raw is None:
        return None, None, f"{where}: no item.price, so the subtotal cannot be checked", {}
    price = to_minor(price_raw)
    if price is None or price < 0:
        return None, f"{where}: item.price {_show(price_raw)} is not an integer of 0 or more", None, {}
    if unpriced:
        return None, None, unpriced, {}
    exact = exact_scaled(price * quantity, scale)
    amount = _round(exact, context)
    return amount, None, None, {"id": line.get("id"), "price": price, "quantity": quantity, "scale": scale,
                                "exact": str(exact), "amount": amount}


def _check_line(index: int, line: object, context: ReadingContext) -> _Line:
    """One line: its amount, and its own totals (checked even when it has no price)."""
    where = f"line_items[{index}]"
    if not isinstance(line, dict):
        return _Line(None, [f"{where}: not an object"], None, [], {})
    amount, error, unpriced, detail = _price_line(line, where, context)
    totals = _line_totals(line, where, amount)
    return _Line(amount, ([error] if error else []) + totals.errors, unpriced, totals.unproven, detail)


def check_lines(checkout: dict[str, Any], context: ReadingContext) -> LineCheck:
    """Each line's amount and own totals, and the checkout subtotal against the lines."""
    lines = checkout.get("line_items")
    if not isinstance(lines, list):
        return LineCheck(["line_items must be a list"], [], None, [])
    errors: list[str] = []
    unpriced: list[str] = []
    unproven: list[str] = []
    calculated = 0
    items = []
    for i, line in enumerate(lines):
        checked = _check_line(i, line, context)
        errors.extend(checked.errors)
        unproven.extend(checked.unproven)
        if checked.unpriced:
            unpriced.append(checked.unpriced)
        if checked.amount is not None:
            calculated += checked.amount
            items.append(checked.detail)

    totals = checkout.get("totals")
    subtotals = [t for t in totals if isinstance(t, dict) and t.get("type") == "subtotal"] \
        if isinstance(totals, list) else []
    if len(subtotals) != 1:
        errors.append(f"totals must have exactly one subtotal, found {len(subtotals)}")
    elif not unpriced:
        stated = to_minor(subtotals[0].get("amount"))
        if stated is None:
            errors.append(_amount_error("subtotal", subtotals[0].get("amount")))
        elif stated != calculated:
            errors.append(f"Subtotal mismatch: line items add up to {calculated}, but subtotal is {stated}")
    return LineCheck(errors, unpriced + unproven, None if unpriced else calculated, items)
