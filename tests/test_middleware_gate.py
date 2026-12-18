"""#40, #43: the middleware's gate must see every request the router sends to a checkout handler."""

import json
import logging

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from qwed_ucp.middleware.fastapi import QWEDUCPMiddleware

# Totals that do not add up: every guard run must refuse it.
BAD_CHECKOUT = json.dumps({
    "currency": "USD",
    "status": "incomplete",
    "line_items": [{"id": "a", "quantity": 1, "price": 1.00}],
    "totals": [{"type": "subtotal", "amount": 1.00}, {"type": "total", "amount": 999999.00}],
})


async def handler(request):
    return JSONResponse({"handler_ran": True})


def client(**options):
    """Every POST reaches the handler unless the middleware stops it."""
    app = Starlette(
        routes=[Route("/{rest:path}", handler, methods=["POST", "PUT", "PATCH", "GET"])],
        middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal", **options)],
    )
    return TestClient(app)


def post(c, path, headers=None):
    return c.post(path, content=BAD_CHECKOUT, headers={"Content-Type": "application/json", **(headers or {})})


def assert_verified_and_blocked(resp):
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VERIFICATION_FAILED"
    assert resp.headers["X-QWED-Verified"] == "false"


class TestGateSeesTheRoutedPath:
    @pytest.mark.parametrize(
        "path",
        [
            "/checkout-sessions",
            "/checkout",
            "/cart",
            "/payment",
            # case (#40)
            "/Checkout-Sessions",
            "/CHECKOUT",
            "/Cart",
            "/PAYMENT",
            # decoded %23 / %3F: the reconstructed URL is cut at # or ? (#43)
            "/tenantA%23/checkout",
            "/tenantA%3F/checkout",
            "/en%23x/cart",
            "/api%3Fv=2/payment",
            # percent-encoded letters and separators the router decodes
            "/check%6Fut",
            "/%43HECKOUT",
            "/tenantA/checkout%2Fsessions",
            # separators and shapes around the path
            "/checkout/",
            "/a//checkout",
            "/v1/checkout-sessions/abc123",
            "/checkout;session=1",
            "/checkout%09",
            "/checkout%0A",
            "/checkout%20",
            # compatibility forms and zero-width characters
            "/ｃｈｅｃｋｏｕｔ",
            "/check​out",
            "/ca­rt",
            "/pay﻿ment",
        ],
    )
    def test_checkout_path_variant_is_verified(self, path):
        assert_verified_and_blocked(post(client(), path))

    @pytest.mark.parametrize(
        "path",
        [
            "/checkou%74%CC%87",
            "/checkout%CC%87",
            "/carts%CC%81",
            "/pay%E2%80%8Bment%CC%87",
            "/CHECKOU%54%CC%87",
            "/checkou%E1%B9%AB",  # precomposed t with dot above
            "/caf%C3%A9/cart",
        ],
        ids=["encoded-t-combining", "combining", "acute", "zw-and-combining", "upper-combining", "precomposed", "accented"],
    )
    def test_combining_mark_after_the_fragment_is_verified(self, path):
        """NFKC alone would compose t + U+0307 into one letter and hide /checkout."""
        app = Starlette(
            routes=[Route("/{rest:path}", handler, methods=["POST"])],
            middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal")],
        )
        assert_verified_and_blocked(post(TestClient(app), path))

    def test_combining_mark_route_from_the_review(self):
        app = Starlette(
            routes=[Route("/checkout{suffix:path}", handler, methods=["POST"])],
            middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal")],
        )
        assert_verified_and_blocked(post(TestClient(app), "/checkou%74%CC%87"))

    @pytest.mark.parametrize("path", ["/health", "/", "/products/42", "/check-out", "/c/art"])
    def test_other_paths_pass_through(self, path):
        resp = post(client(), path)
        assert resp.status_code == 200
        assert resp.json() == {"handler_ran": True}

    def test_host_header_does_not_hide_the_path(self):
        """CVE-2026-48710 shape: a Host that empties the reconstructed URL path."""
        assert_verified_and_blocked(post(client(), "/checkout", headers={"Host": "x#"}))
        assert_verified_and_blocked(post(client(), "/checkout", headers={"Host": "x?"}))

    def test_mounted_app_is_verified(self):
        inner = Starlette(
            routes=[Route("/checkout", handler, methods=["POST"])],
            middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal")],
        )
        app = Starlette(routes=[Mount("/shop", app=inner)])
        assert_verified_and_blocked(post(TestClient(app), "/shop/checkout"))
        assert_verified_and_blocked(post(TestClient(app), "/SHOP/../shop/Checkout"))

    @pytest.mark.parametrize("method", ["post", "Post", "PATCH", "put"])
    def test_configured_methods_are_case_insensitive(self, method):
        c = client(verify_methods=[method])
        resp = c.request(method.upper(), "/checkout", content=BAD_CHECKOUT)
        assert_verified_and_blocked(resp)

    @pytest.mark.parametrize("configured", ["/Checkout", "/CHECKOUT", "/ｃｈｅｃｋｏｕｔ", "/check\u200bout"])
    def test_configured_paths_are_folded_too(self, configured):
        assert_verified_and_blocked(post(client(verify_paths=[configured]), "/checkout"))

    def test_gate_reads_the_scope_path_not_the_reconstructed_url(self):
        """Unit check on the gate with a scope whose URL would be cut at '#'."""
        mw = QWEDUCPMiddleware(app=handler, amount_format="decimal")
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/tenantA#/checkout",
            "raw_path": b"/tenantA%23/checkout",
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"x#")],
            "server": None,
            "scheme": "http",
        }
        assert mw._should_verify(Request(scope)) is True

    @pytest.mark.parametrize("method", ["post", "Post"])
    def test_request_method_is_folded(self, method):
        mw = QWEDUCPMiddleware(app=handler, amount_format="decimal")
        scope = {"type": "http", "method": method, "path": "/checkout", "headers": [], "query_string": b""}
        assert mw._should_verify(Request(scope)) is True

    def test_query_string_is_not_the_path(self):
        """The router ignores the query; so does the gate."""
        resp = post(client(), "/x?next=/checkout")
        assert resp.status_code == 200

    def test_empty_lists_fall_back_to_the_defaults(self):
        assert_verified_and_blocked(post(client(verify_paths=[], verify_methods=[]), "/cart"))

    @pytest.mark.parametrize("option", ["verify_paths", "verify_methods"])
    @pytest.mark.parametrize("value", [[b"/checkout"], [None], [1]])
    def test_non_string_entries_are_refused(self, option, value):
        with pytest.raises(TypeError):
            QWEDUCPMiddleware(app=handler, amount_format="decimal", **{option: value})

    @pytest.mark.parametrize(
        ("scope_path", "root_path", "raw_path"),
        [
            ("/x", "", b"/Checkout"),  # only the raw path names it
            ("/x", "", b"/tenantA%2Fcheckout"),  # only the decoded raw path names it
            ("/x", "/checkout", b""),  # only root_path + path names it
        ],
    )
    def test_root_path_and_raw_path_are_checked_too(self, scope_path, root_path, raw_path):
        """Any spelling of the path that names a checkout fragment verifies."""
        mw = QWEDUCPMiddleware(app=handler, amount_format="decimal")
        scope = {"type": "http", "method": "POST", "path": scope_path, "root_path": root_path,
                 "raw_path": raw_path, "headers": [], "query_string": b""}
        assert mw._should_verify(Request(scope)) is True

    def test_unreadable_path_is_verified_and_logged(self, caplog):
        """If the URL cannot be rebuilt, the gate verifies rather than skips."""

        class Unreadable(Request):
            @property
            def url(self):
                raise ValueError("bad Host header")

        mw = QWEDUCPMiddleware(app=handler, amount_format="decimal")
        scope = {"type": "http", "method": "POST", "path": "/health", "headers": [], "query_string": b""}
        with caplog.at_level(logging.WARNING, logger="qwed_ucp.middleware"):
            assert mw._should_verify(Unreadable(scope)) is True
        assert any("could not be read" in r.getMessage() for r in caplog.records)
        # The method check still comes first.
        get_scope = dict(scope, method="GET")
        assert mw._should_verify(Unreadable(get_scope)) is False

    def test_fail_open_response_carries_the_error_header(self):
        resp = post(client(block_on_failure=False, acknowledge_fail_open=True), "/checkout")
        assert resp.headers["X-QWED-Verified"] == "false"
        assert resp.headers["X-QWED-Error"]

    @pytest.mark.parametrize(
        ("option", "value"),
        [("verify_methods", "POST"), ("verify_methods", b"POST"), ("verify_paths", "/checkout"), ("verify_paths", b"/cart")],
    )
    def test_a_single_string_is_refused(self, option, value):
        """A bare string is not a list: "POST" would be read as {"P", "O", "S", "T"}."""
        with pytest.raises(TypeError, match="not a single string"):
            QWEDUCPMiddleware(app=handler, amount_format="decimal", **{option: value})

    @pytest.mark.parametrize("value", [("POST",), {"POST"}, ["POST"]], ids=["tuple", "set", "list"])
    def test_any_collection_of_methods_works(self, value):
        assert_verified_and_blocked(post(client(verify_methods=value), "/checkout"))

    def test_logged_path_cannot_forge_a_log_line(self, caplog):
        c = client(block_on_failure=False, acknowledge_fail_open=True)
        with caplog.at_level(logging.WARNING, logger="qwed_ucp.middleware"):
            post(c, "/checkout%0AINFO%20forged%20line")
        messages = [r.getMessage() for r in caplog.records if "passed on" in r.getMessage()]
        assert messages
        assert all("\n" not in m for m in messages)

    def test_get_is_not_verified_by_default(self):
        resp = client().get("/checkout")
        assert resp.status_code == 200


class TestGuardErrorsFailClosed:
    @pytest.mark.parametrize(
        "body",
        ['{"line_items": [1]}', '{"line_items": "x"}', '{"discounts": [null]}', '{"totals": [1, 2]}'],
    )
    def test_body_a_guard_cannot_read_is_refused(self, body):
        c = TestClient(Starlette(
            routes=[Route("/{rest:path}", handler, methods=["POST"])],
            middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal")],
        ), raise_server_exceptions=False)
        resp = c.post("/CHECKOUT", content=body)
        assert resp.status_code == 422, resp.text
        assert resp.headers["X-QWED-Verified"] == "false"

    def test_guard_error_is_not_passed_on_silently_when_fail_open(self, caplog):
        c = TestClient(Starlette(
            routes=[Route("/{rest:path}", handler, methods=["POST"])],
            middleware=[Middleware(QWEDUCPMiddleware, amount_format="decimal", block_on_failure=False, acknowledge_fail_open=True)],
        ), raise_server_exceptions=False)
        with caplog.at_level(logging.WARNING, logger="qwed_ucp.middleware"):
            resp = c.post("/checkout", content='{"totals": [1, 2]}')
        assert resp.headers["X-QWED-Verified"] == "false"
        assert any("raised" in r.getMessage() for r in caplog.records)


class TestFailOpenNeedsAcknowledgment:
    """#40: block_on_failure=False lets failed checkouts through; it must be asked for in so many words."""

    def test_block_on_failure_false_alone_is_refused(self):
        with pytest.raises(ValueError, match="acknowledge_fail_open"):
            QWEDUCPMiddleware(app=handler, amount_format="decimal", block_on_failure=False)

    @pytest.mark.parametrize("ack", [1, "yes", "True", None, False])
    def test_acknowledgment_must_be_exactly_true(self, ack):
        with pytest.raises(ValueError):
            QWEDUCPMiddleware(app=handler, amount_format="decimal", block_on_failure=False, acknowledge_fail_open=ack)

    @pytest.mark.parametrize("value", [0, None, "", "false"])
    def test_block_on_failure_must_be_a_bool(self, value):
        with pytest.raises(TypeError):
            QWEDUCPMiddleware(app=handler, amount_format="decimal", block_on_failure=value)

    def test_acknowledged_fail_open_passes_and_logs(self, caplog):
        c = client(block_on_failure=False, acknowledge_fail_open=True)
        with caplog.at_level(logging.WARNING, logger="qwed_ucp.middleware"):
            resp = post(c, "/checkout")
        assert resp.status_code == 200
        assert resp.headers["X-QWED-Verified"] == "false"
        assert any("did not verify" in r.getMessage() and "/checkout" in r.getMessage() for r in caplog.records)

    def test_default_blocks(self):
        assert_verified_and_blocked(post(client(), "/checkout"))
