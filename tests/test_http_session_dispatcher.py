"""Offline routing and in-memory round-trip tests for the local dispatcher."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.http_session_dispatcher import dispatch_session_request
from backend.order_service import OrderService
from backend.session_creation import InMemorySessionCreationStorage, SessionCreationService
from backend.session_service import SessionValidationService


class FixedClock:
    def now(self) -> datetime:
        return datetime(2028, 1, 1, 12, tzinfo=timezone.utc)


class TestHttpSessionDispatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.creator = Mock(spec=SessionCreationService)
        self.validator = Mock(spec=SessionValidationService)

    def post_event(self) -> dict:
        return {"requestContext": {"http": {"method": "POST"}},
                "rawPath": "/api/sessions", "body": "{}", "rawQueryString": ""}

    def get_event(self, reference: str) -> dict:
        return {"requestContext": {"http": {"method": "GET"}},
                "rawPath": "/api/session", "headers": {"X-Demo-Session": reference}, "rawQueryString": ""}

    def order_event(self, reference: str = "synthetic-routing-reference") -> dict:
        return {**self.get_event(reference), "rawPath": "/api/orders/synthetic-order-1"}

    def assert_error(self, response: dict, status: int, code: str, message: str) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(response["headers"], {
            "Content-Type": "application/json", "Cache-Control": "no-store",
        })
        self.assertEqual(json.loads(response["body"]), {"error": {"code": code, "message": message}})

    def test_matching_events_are_passed_unchanged_to_correct_adapter(self) -> None:
        post = self.post_event()
        get = self.get_event("synthetic-routing-reference")
        post_response = {"statusCode": 201, "headers": {}, "body": "post-adapter-response"}
        get_response = {"statusCode": 200, "headers": {}, "body": "get-adapter-response"}
        with (patch("backend.http_session_dispatcher.handle_session_creation_request", return_value=post_response) as create,
              patch("backend.http_session_dispatcher.handle_session_request", return_value=get_response) as read):
            self.assertIs(dispatch_session_request(post, self.creator, self.validator), post_response)
            self.assertIs(dispatch_session_request(get, self.creator, self.validator), get_response)
        create.assert_called_once_with(post, self.creator)
        read.assert_called_once_with(get, self.validator)
        self.creator.create_session_details.assert_not_called()
        self.validator.validate.assert_not_called()

    def test_order_event_is_passed_unchanged_when_service_is_provided(self) -> None:
        event = self.order_event()
        orders = Mock(spec=OrderService)
        expected = {"statusCode": 200, "headers": {}, "body": "order-adapter-response"}
        with (patch("backend.http_session_dispatcher.handle_order_request", return_value=expected) as read_order,
              patch("backend.http_session_dispatcher.handle_session_request") as read_session,
              patch("backend.http_session_dispatcher.handle_session_creation_request") as create):
            self.assertIs(dispatch_session_request(event, self.creator, self.validator, orders), expected)
        read_order.assert_called_once_with(event, orders)
        read_session.assert_not_called()
        create.assert_not_called()

    def test_order_route_is_unavailable_without_service(self) -> None:
        with patch("backend.http_session_dispatcher.handle_order_request") as read_order:
            self.assert_error(dispatch_session_request(self.order_event(), self.creator, self.validator),
                              404, "NOT_FOUND", "Not found.")
        read_order.assert_not_called()

    def test_order_list_event_is_passed_unchanged_when_enabled(self) -> None:
        event = {**self.get_event("synthetic-routing-reference"),
                 "rawPath": "/api/orders", "rawQueryString": "limit=1&pageToken=synthetic-token"}
        orders = Mock(spec=OrderService)
        expected = {"statusCode": 200, "headers": {}, "body": "list-adapter-response"}
        with (patch("backend.http_session_dispatcher.handle_order_list_request", return_value=expected) as read_list,
              patch("backend.http_session_dispatcher.handle_order_request") as read_order,
              patch("backend.http_session_dispatcher.handle_session_request") as read_session,
              patch("backend.http_session_dispatcher.handle_session_creation_request") as create):
            self.assertIs(dispatch_session_request(
                event, self.creator, self.validator, orders, enable_order_list=True,
            ), expected)
        read_list.assert_called_once_with(event, orders)
        self.assertIs(read_list.call_args.args[0], event)
        read_order.assert_not_called()
        read_session.assert_not_called()
        create.assert_not_called()
        orders.read_order_page_with_token.assert_not_called()

    def test_order_list_route_requires_service_and_explicit_enablement(self) -> None:
        event = {**self.get_event("synthetic-routing-reference"), "rawPath": "/api/orders"}
        orders = Mock(spec=OrderService)
        for service, enabled in ((None, False), (None, True), (orders, False)):
            with self.subTest(service_provided=service is not None, enabled=enabled):
                with patch("backend.http_session_dispatcher.handle_order_list_request") as read_list:
                    self.assert_error(dispatch_session_request(
                        event, self.creator, self.validator, service, enable_order_list=enabled,
                    ), 404, "NOT_FOUND", "Not found.")
                read_list.assert_not_called()
        orders.read_order_page_with_token.assert_not_called()
        self.validator.validate.assert_not_called()

    def test_enabled_order_list_rejects_unsupported_methods_and_paths(self) -> None:
        orders = Mock(spec=OrderService)
        for method, path in (("POST", "/api/orders"), ("DELETE", "/api/orders"),
                             ("GET", "/api/orders-extra")):
            event = {"requestContext": {"http": {"method": method}}, "rawPath": path}
            with self.subTest(method=method, path=path):
                with (patch("backend.http_session_dispatcher.handle_order_list_request") as read_list,
                      patch("backend.http_session_dispatcher.handle_order_request") as read_order):
                    self.assert_error(dispatch_session_request(
                        event, self.creator, self.validator, orders, enable_order_list=True,
                    ), 404, "NOT_FOUND", "Not found.")
                read_list.assert_not_called()
                read_order.assert_not_called()

    def test_order_list_and_unsupported_methods_stay_unavailable_with_service(self) -> None:
        orders = Mock(spec=OrderService)
        for event in ({**self.order_event(), "rawPath": "/api/orders"},
                      {**self.order_event(), "requestContext": {"http": {"method": "POST"}}},
                      {**self.order_event(), "rawPath": "/api/other/synthetic-order-1"}):
            with self.subTest(event=event):
                with patch("backend.http_session_dispatcher.handle_order_request") as read_order:
                    self.assert_error(dispatch_session_request(event, self.creator, self.validator, orders),
                                      404, "NOT_FOUND", "Not found.")
                    read_order.assert_not_called()
        orders.get_order.assert_not_called()

    def test_malformed_event_structure_does_not_invoke_order_adapter(self) -> None:
        orders = Mock(spec=OrderService)
        private = "synthetic-private-reference"
        for event in (None, {"requestContext": {"http": {"method": "GET"}}, "rawPath": [private]},
                      {"requestContext": {"http": private}, "rawPath": "/api/orders/synthetic-order-1"}):
            with self.subTest(event=event):
                with (patch("backend.http_session_dispatcher.handle_order_request") as read_order,
                      patch("logging.Logger._log") as log, patch("builtins.print") as output):
                    response = dispatch_session_request(event, self.creator, self.validator, orders)
                    self.assert_error(response, 400, "INVALID_REQUEST", "Invalid request.")
                    self.assertNotIn(private, json.dumps(response))
                read_order.assert_not_called()
                log.assert_not_called()
                output.assert_not_called()

    def test_unsupported_paths_and_methods_return_404_without_invoking_services(self) -> None:
        events = (
            {**self.post_event(), "rawPath": "/api/orders"},
            {**self.post_event(), "requestContext": {"http": {"method": "GET"}}},
            {**self.get_event("synthetic-routing-reference"), "requestContext": {"http": {"method": "POST"}}},
            {**self.get_event("synthetic-routing-reference"), "requestContext": {"http": {"method": "DELETE"}}},
        )
        with (patch("backend.http_session_dispatcher.handle_session_creation_request") as create,
              patch("backend.http_session_dispatcher.handle_session_request") as read):
            for event in events:
                with self.subTest(method=event["requestContext"], path=event["rawPath"]):
                    self.assert_error(dispatch_session_request(event, self.creator, self.validator),
                                      404, "NOT_FOUND", "Not found.")
        create.assert_not_called()
        read.assert_not_called()
        self.creator.create_session_details.assert_not_called()
        self.validator.validate.assert_not_called()

    def test_malformed_structure_returns_generic_400_without_logging_or_disclosure(self) -> None:
        secret = "synthetic-private-request-reference"
        events = (None, [], {"body": secret}, {"requestContext": None, "body": secret},
                  {"requestContext": {"http": secret}, "rawPath": "/api/session"},
                  {"requestContext": {"http": {}}, "rawPath": "/api/session"},
                  {"requestContext": {"http": {"method": 42}}, "rawPath": "/api/session"},
                  {"requestContext": {"http": {"method": "GET"}}, "rawPath": [secret]})
        with (patch("backend.http_session_dispatcher.handle_session_creation_request") as create,
              patch("backend.http_session_dispatcher.handle_session_request") as read,
              patch("logging.Logger._log") as log, patch("builtins.print") as output):
            for event in events:
                response = dispatch_session_request(event, self.creator, self.validator)
                self.assert_error(response, 400, "INVALID_REQUEST", "Invalid request.")
                self.assertNotIn(secret, json.dumps(response))
        create.assert_not_called()
        read.assert_not_called()
        log.assert_not_called()
        output.assert_not_called()
        self.creator.create_session_details.assert_not_called()
        self.validator.validate.assert_not_called()

    def test_in_memory_post_get_round_trip(self) -> None:
        clock = FixedClock()
        storage = InMemorySessionCreationStorage()
        creator = SessionCreationService(storage, clock, timedelta(hours=2))
        validator = SessionValidationService(storage, clock)
        with (patch("backend.session_creation.generate_session_reference", return_value="synthetic-round-trip-reference"),
              patch("logging.Logger._log") as log, patch("builtins.print") as output):
            post = dispatch_session_request(self.post_event(), creator, validator)
            self.assertEqual(post["statusCode"], 201)
            self.assertEqual(post["headers"]["Cache-Control"], "no-store")
            created = json.loads(post["body"])
            self.assertEqual(created, {"sessionReference": "synthetic-round-trip-reference",
                                       "expiresAt": "2028-01-01T14:00:00Z"})
            get = dispatch_session_request(self.get_event(created["sessionReference"]), creator, validator)
        self.assertEqual(get["statusCode"], 200)
        self.assertEqual(get["headers"]["Cache-Control"], "no-store")
        self.assertEqual(json.loads(get["body"]), {"current": True, "expiresAt": created["expiresAt"]})
        self.assertNotIn(created["sessionReference"], json.dumps(get))
        session = storage.get_session(created["sessionReference"])
        self.assertNotIn(session.session_id, json.dumps(get))
        self.assertNotIn(session.customer_id, json.dumps(get))
        log.assert_not_called()
        output.assert_not_called()
