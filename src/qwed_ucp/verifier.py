"""Removed: the Commerce Controller from before the core guards (#87).

Its ``UCPVerifier`` returned ``verified: True`` for a checkout it did not
check: one without ``grand_total``, or without both ``status`` and
``intent``, which is every UCP checkout. Importing this module raises, so an
old import fails loudly instead of passing checkouts. It is to be removed in
0.8.0.

Use ``qwed_ucp.UCPVerifier`` (``qwed_ucp.core.UCPVerifier``), which runs the
Money, State, Structure and Line Items guards and fails closed.
"""

raise ImportError(
    "qwed_ucp.verifier was removed: its UCPVerifier returned verified: True for checkouts it did not "
    "check (#87). Use qwed_ucp.UCPVerifier (qwed_ucp.core.UCPVerifier) instead."
)
