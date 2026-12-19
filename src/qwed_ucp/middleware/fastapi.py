"""FastAPI Middleware for QWED-UCP.

Automatically verify UCP transactions before processing.
Intercepts checkout requests and validates them using QWED guards.

Usage:
    from fastapi import FastAPI
    from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware
    
    app = FastAPI()
    app.add_middleware(QWEDUCPMiddleware)
"""

import json
import logging
import unicodedata
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import unquote

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from qwed_ucp.context import ReadingContext, make_context
from qwed_ucp.core import UCPVerifier
from qwed_ucp.guards.currency import CurrencyGuard
from qwed_ucp.guards.discount import DiscountGuard

logger = logging.getLogger("qwed_ucp.middleware")


def _forms(text: str) -> set[str]:
    """The spellings of ``text`` the gate compares: as given, and folded.

    Folded is: format characters (zero-width, soft hyphen, BOM) removed,
    compatibility forms decomposed (NFKD), case removed. NFKD, not NFKC:
    composition would join a combining mark to the letter before it
    (``t`` + U+0307 is ``ṫ``) and hide ``/checkout`` in ``/checkout\u0307``.
    The text as given is kept too, so every match the plain comparison makes
    is still made. A match in either form verifies the request.
    """
    stripped = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return {text, unicodedata.normalize("NFKD", stripped).casefold()}


def _request_paths(request: Request) -> set[str]:
    """Every spelling of the request path the gate checks, in every form.

    The router dispatches on ``scope["path"]``; ``request.url.path`` is
    rebuilt from it and from the Host header, and loses everything after a
    decoded ``#`` or ``?``. The raw path, the path under ``root_path`` and
    the rebuilt URL path are checked as well: a match on any one of them
    verifies the request, so the gate never sees less than before. Raises
    when the URL cannot be rebuilt; the caller then verifies the request.
    """
    scope = request.scope
    path = scope.get("path") or ""
    candidates = {path, (scope.get("root_path") or "") + path}
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, bytes | bytearray):
        raw = bytes(raw_path).decode("latin-1")
        candidates.update((raw, unquote(raw)))
    candidates.add(request.url.path)
    return {form for c in candidates if isinstance(c, str) for form in _forms(c)}


class QWEDUCPMiddleware(BaseHTTPMiddleware):
    """
    FastAPI/Starlette middleware for QWED-UCP verification.
    
    Intercepts checkout-related requests and validates them
    before passing to the handler.
    
    Configuration:
        - verify_paths: Path fragments to verify (default: /checkout-sessions,
          /checkout, /cart, /payment). A request is verified when any of them
          occurs anywhere in its path, compared without case, compatibility
          forms or zero-width characters, on the path the router dispatches.
        - verify_methods: HTTP methods to verify (default: POST, PUT, PATCH)
        - block_on_failure: If True (default), return 422 on verification
          failure. False passes failed checkouts to the handler and needs
          ``acknowledge_fail_open=True``.
        - include_details: If True, include verification details in response
    """
    
    # Default paths that contain checkout data
    DEFAULT_VERIFY_PATHS = [
        "/checkout-sessions",
        "/checkout",
        "/cart",
        "/payment",
    ]
    
    # HTTP methods that modify data
    DEFAULT_VERIFY_METHODS = ["POST", "PUT", "PATCH"]
    
    def __init__(
        self,
        app,
        verify_paths: list[str] | None = None,
        verify_methods: list[str] | None = None,
        block_on_failure: bool = True,
        include_details: bool = True,
        use_advanced_guards: bool = True,
        acknowledge_fail_open: bool = False,
        amount_format: str | None = None,
        spec_version: str | None = None,
        rounding_mode: str | None = None,
    ):
        """
        Initialize QWED-UCP middleware.
        
        Args:
            app: FastAPI/Starlette application
            verify_paths: Path fragments to verify (matched anywhere in the
                path, without case)
            verify_methods: HTTP methods to verify (without case)
            block_on_failure: Block request if verification fails
            include_details: Include guard details in error response
            use_advanced_guards: Also run the Discount and Currency guards
                (the Line Items Guard always runs, as a core guard). They
                read decimal amounts, so they run only with
                ``amount_format="decimal"``; in the minor format the Money
                Guard checks the discount.
            acknowledge_fail_open: Required (exactly True) with
                ``block_on_failure=False``, which lets checkouts that fail
                verification reach the handler
            amount_format, spec_version, rounding_mode: How amounts are read,
                as for ``UCPVerifier`` (default: integer minor units, UCP
                2026-08-25, half up)
        """
        super().__init__(app)
        if type(block_on_failure) is not bool:
            raise TypeError("block_on_failure must be a bool")
        if not block_on_failure:
            if acknowledge_fail_open is not True:
                raise ValueError(
                    "block_on_failure=False passes checkouts that fail verification to the handler; "
                    "pass acknowledge_fail_open=True to run that way"
                )
            logger.warning(
                "QWEDUCPMiddleware runs fail-open (block_on_failure=False): "
                "checkouts that fail verification reach the handler"
            )
        # A bare string would be read one character at a time: "POST" as
        # {"P", "O", "S", "T"}, which turns verification off.
        if isinstance(verify_paths, str | bytes):
            raise TypeError("verify_paths must be a list of strings, not a single string")
        if isinstance(verify_methods, str | bytes):
            raise TypeError("verify_methods must be a list of strings, not a single string")
        self.verify_paths = verify_paths or self.DEFAULT_VERIFY_PATHS
        self.verify_methods = verify_methods or self.DEFAULT_VERIFY_METHODS
        if not all(isinstance(p, str) for p in self.verify_paths):
            raise TypeError("verify_paths must be strings")
        if not all(isinstance(m, str) for m in self.verify_methods):
            raise TypeError("verify_methods must be strings")
        self._path_forms = {form for p in self.verify_paths for form in _forms(p)}
        self._methods = {m.upper() for m in self.verify_methods}
        self.block_on_failure = block_on_failure
        self.include_details = include_details
        self.context = make_context(
            amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode)
        self.use_advanced_guards = use_advanced_guards and not self.context.minor

        self.verifier = UCPVerifier(context=self.context)
        self.discount_guard = DiscountGuard() if self.use_advanced_guards else None
        self.currency_guard = CurrencyGuard() if self.use_advanced_guards else None
    
    async def dispatch(
        self, 
        request: Request, 
        call_next: Callable
    ) -> Response:
        """Process request and verify if applicable."""
        
        # Check if this request should be verified
        if not self._should_verify(request):
            return await call_next(request)
        
        # Read and parse request body — fail closed on unparseable input
        try:
            body = await request.body()
            if not body:
                return self._create_error_response({
                    "verified": False,
                    "error": "Empty request body: cannot verify empty payload",
                    "guards_passed": 0,
                    "guards_failed": 0,
                    "details": [],
                }, code="UNPARSEABLE_REQUEST")
            
            checkout_data = json.loads(body)
            if not isinstance(checkout_data, dict):
                return self._create_error_response({
                    "verified": False,
                    "error": "Invalid request body: expected JSON object",
                    "guards_passed": 0,
                    "guards_failed": 0,
                    "details": [],
                }, code="UNPARSEABLE_REQUEST")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._create_error_response({
                "verified": False,
                "error": "Malformed request body: expected JSON",
                "guards_passed": 0,
                "guards_failed": 0,
                "details": [],
            }, code="UNPARSEABLE_REQUEST")
        
        # Run verification — MUST reject before call_next so the handler
        # never executes with an invalid checkout (fail-closed ordering).
        try:
            verification_result = self._verify_checkout(checkout_data)
        except Exception as e:
            # A guard that cannot read the checkout has not verified it.
            logger.warning("Verification raised %s: %r", type(e).__name__, str(e))
            verification_result = {
                "verified": False,
                "error": f"Verification could not run on this checkout ({type(e).__name__})",
                "guards_passed": 0,
                "guards_failed": 0,
                "details": [],
            }
        
        if not verification_result["verified"]:
            if self.block_on_failure:
                return self._create_error_response(verification_result)
            logger.warning(
                "Checkout did not verify and was passed on (block_on_failure=False): %r %r: %r",
                request.method,
                request.scope.get("path"),
                verification_result.get("error", "Unknown"),
            )
        
        # Only reach the handler when verification passes
        response = await call_next(request)
        
        if verification_result["verified"]:
            response.headers["X-QWED-Verified"] = "true"
            response.headers["X-QWED-Guards-Passed"] = str(
                verification_result["guards_passed"]
            )
        else:
            response.headers["X-QWED-Verified"] = "false"
            response.headers["X-QWED-Error"] = verification_result.get("error", "Unknown")
        
        return response
    
    def _should_verify(self, request: Request) -> bool:
        """Check if request should be verified."""
        if str(request.method).upper() not in self._methods:
            return False
        try:
            paths = _request_paths(request)
        except Exception as e:
            # A path the gate cannot read is verified, never waved through.
            logger.warning("Request path could not be read (%s: %r); verifying the request", type(e).__name__, str(e))
            return True
        return any(vp in path for vp in self._path_forms for path in paths)
    
    def _verify_checkout(self, checkout_data: dict) -> dict:
        """Run all verification guards."""
        results = {
            "verified": True,
            "guards_passed": 0,
            "guards_failed": 0,
            "details": [],
            "context": self.context.as_dict(),
        }
        
        # Core verification (Money, State, Schema, Line Items)
        core_result = self.verifier.verify_checkout(checkout_data)
        
        if not core_result.verified:
            results["verified"] = False
            results["error"] = "Core verification failed"
        
        for guard in core_result.guards:
            if guard.verified:
                results["guards_passed"] += 1
            else:
                results["guards_failed"] += 1
                if "error" not in results:
                    results["error"] = guard.error
            
            results["details"].append({
                "guard": guard.guard_name,
                "verified": guard.verified,
                "error": guard.error
            })
        
        # Advanced guards
        if self.use_advanced_guards:
            # Discount
            if self.discount_guard:
                disc_result = self.discount_guard.verify(checkout_data)
                self._add_guard_result(results, "Discount Guard", disc_result)
            
            # Currency
            if self.currency_guard:
                curr_result = self.currency_guard.verify(checkout_data)
                self._add_guard_result(results, "Currency Guard", curr_result)
        
        return results
    
    def _add_guard_result(self, results: dict, name: str, guard_result) -> None:
        """Add a guard result to the results dict."""
        if guard_result.verified:
            results["guards_passed"] += 1
        else:
            results["guards_failed"] += 1
            results["verified"] = False
            if "error" not in results:
                results["error"] = guard_result.error
        
        results["details"].append({
            "guard": name,
            "verified": guard_result.verified,
            "error": guard_result.error
        })
    
    def _create_error_response(self, verification_result: dict, code: str = "VERIFICATION_FAILED") -> JSONResponse:
        """Create error response for failed verification."""
        content = {
            "error": "QWED-UCP Verification Failed",
            "message": verification_result.get("error", "Transaction verification failed"),
            "code": code,
            "context": self.context.as_dict(),
        }
        
        if self.include_details:
            content["details"] = {
                "guards_passed": verification_result["guards_passed"],
                "guards_failed": verification_result["guards_failed"],
                "guards": verification_result["details"]
            }
        
        return JSONResponse(
            status_code=422,
            content=content,
            headers={
                "X-QWED-Verified": "false",
                "X-QWED-Error": verification_result.get("error", "Unknown")[:100]
            }
        )


def _run_advanced_guards(body, result, disc_guard, curr_guard):
    """Run advanced guards against body and update result in-place."""
    for name, guard in (("Discount", disc_guard), ("Currency", curr_guard)):
        if guard is None:
            continue
        gr = guard.verify(body)
        if not gr.verified:
            result["verified"] = False
            if "error" not in result:
                result["error"] = gr.error
        result["guards"].append({"name": name, "ok": gr.verified})


def create_verification_dependency(
    verifier: UCPVerifier | None = None,
    use_advanced_guards: bool = True,
    *,
    amount_format: str | None = None,
    spec_version: str | None = None,
    rounding_mode: str | None = None,
):
    """
    Create a FastAPI dependency for manual verification.
    
    Usage:
        from fastapi import Depends
        
        verify = create_verification_dependency()
        
        @app.post("/checkout")
        async def create_checkout(
            checkout: dict,
            verification = Depends(verify)
        ):
            if not verification["verified"]:
                raise HTTPException(422, verification["error"])
            ...

    The amounts are read in ``verifier``'s context when it is given, else in
    the one the options make (as for ``UCPVerifier``). The Discount and
    Currency guards run in the decimal format, and with a verifier that has
    no ``context``; not in the minor format.
    """
    if verifier is not None and any(o is not None for o in (amount_format, spec_version, rounding_mode)):
        raise ValueError("pass either verifier or amount_format/spec_version/rounding_mode, not both")
    setup = _dependency_setup(
        verifier or UCPVerifier(amount_format=amount_format, spec_version=spec_version, rounding_mode=rounding_mode),
        use_advanced_guards)

    async def verify_checkout(request: Request):
        return await _verify_request(request, setup)

    return verify_checkout


class _DependencySetup(NamedTuple):
    verifier: Any
    record: dict | None  # the verifier's context as recorded, if it has one
    discount_guard: DiscountGuard | None
    currency_guard: CurrencyGuard | None


def _dependency_setup(verifier: Any, use_advanced_guards: bool) -> _DependencySetup:
    context = getattr(verifier, "context", None)
    # A verifier that does not say how it reads amounts keeps the Discount and
    # Currency guards, as before 0.7.0: an unknown context waives nothing.
    decimal = not isinstance(context, ReadingContext) or not context.minor
    record = context.as_dict() if isinstance(context, ReadingContext) else None
    advanced = use_advanced_guards and decimal
    return _DependencySetup(verifier, record, DiscountGuard() if advanced else None,
                            CurrencyGuard() if advanced else None)


async def _verify_request(request: Request, setup: _DependencySetup) -> dict:
    """The dependency's result for one request."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"verified": False, "error": "Malformed request body: expected JSON", "guards": [],
                "context": setup.record}

    if not isinstance(body, dict):
        return {"verified": False, "error": "Invalid request body: expected JSON object", "guards": [],
                "context": setup.record}

    core = setup.verifier.verify_checkout(body)
    result = {"verified": True, "guards": [], "context": getattr(core, "context", setup.record)}
    if not core.verified:
        result["verified"] = False
        result["error"] = "Core verification failed"

    for g in core.guards:
        result["guards"].append({"name": g.guard_name, "ok": g.verified})

    _run_advanced_guards(body, result, setup.discount_guard, setup.currency_guard)

    return result
