"""Offline tests for the local HTTP session-read adapter."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.domain.session import Session
from backend.http_session import handle_session_request
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import SessionValidationService


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestHttpSession(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-reference-only-for-tests"
        self.expiration = datetime(2027, 2, 1, 16, tzinfo=timezone(timedelta(hours=2)))
        self.clock = FixedClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc))
        self.session = Session("internal-session-id", "internal-customer-id", self.expiration)
        self.repository = InMemorySessionRepository({self.reference: self.session})
        self.validator = SessionValidationService(self.repository, self.clock)

    def event(self, headers: dict | None = None, **changes: object) -> dict:
        event = {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/api/session",
                 "headers": {"X-Demo-Session": self.reference} if headers is None else headers,
                 "rawQueryString": ""}
        event.update(changes)
        return event

    def check_response(self, response: dict, status: int, body: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), body)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        for secret in (self.reference, "internal-session-id", "internal-customer-id", "SESSION#", "PK", "SK"):
            self.assertNotIn(secret, json.dumps(response))

    def test_valid_session_returns_only_public_fields_and_utc_expiration(self) -> None:
        response = handle_session_request(self.event(), self.validator)
        self.check_response(response, 200, {"current": True, "expiresAt": "2027-02-01T14:00:00Z"})
        self.assertEqual(set(json.loads(response["body"])), {"current", "expiresAt"})

    def test_header_is_case_insensitive(self) -> None:
        for name in ("x-demo-session", "X-DEMO-SESSION", "x-DeMo-SeSsIoN"):
            with self.subTest(name=name):
                self.check_response(handle_session_request(self.event({name: self.reference}), self.validator),
                                    200, {"current": True, "expiresAt": "2027-02-01T14:00:00Z"})

    def test_missing_empty_malformed_and_duplicate_headers_are_unauthorized(self) -> None:
        invalid = ({}, {"X-Demo-Session": ""}, {"X-Demo-Session": " "},
                   {"X-Demo-Session": "abc def"}, {"X-Demo-Session": "a,b"},
                   {"X-Demo-Session": 42}, {"X-Demo-Session": self.reference, "x-demo-session": self.reference})
        validator = Mock(spec=SessionValidationService)
        for headers in invalid:
            with self.subTest(headers=headers):
                response = handle_session_request(self.event(headers), validator)
                self.check_response(response, 401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
                self.assertEqual(response["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        validator.validate.assert_not_called()

    def test_unknown_and_expired_sessions_have_identical_401_responses(self) -> None:
        unknown = handle_session_request(self.event({"X-Demo-Session": "unknown-reference"}), self.validator)
        self.clock.instant = self.expiration
        expired = handle_session_request(self.event(), self.validator)
        self.assertEqual(unknown, expired)
        self.check_response(expired, 401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
        self.assertEqual(expired["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')

    def test_repository_failure_returns_generic_503_without_logging(self) -> None:
        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError("private database key SESSION# and synthetic-reference-only-for-tests")
        validator = SessionValidationService(repository, self.clock)
        with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
            response = handle_session_request(self.event(), validator)
        self.check_response(response, 503, {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})
        log.assert_not_called()
        output.assert_not_called()

    def test_invalid_stored_expiration_is_503_not_401(self) -> None:
        for expiration in ("invalid", datetime(2027, 2, 1, 14)):
            with self.subTest(expiration=expiration):
                session = Session("internal-session-id", "internal-customer-id", expiration)
                validator = SessionValidationService(InMemorySessionRepository({self.reference: session}), self.clock)
                self.check_response(handle_session_request(self.event(), validator), 503,
                                    {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})

    def test_unexpected_query_parameters_are_400(self) -> None:
        for changes in ({"rawQueryString": "unexpected=1", "queryStringParameters": {"unexpected": "1"}},
                        {"rawQueryString": "unexpected"}, {"queryStringParameters": {"unexpected": "1"}}):
            with self.subTest(changes=changes):
                self.check_response(handle_session_request(self.event(**changes), self.validator), 400,
                                    {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})

    def test_absent_null_and_empty_body_are_accepted(self) -> None:
        for changes in ({}, {"body": None}, {"body": ""}):
            with self.subTest(changes=changes):
                self.check_response(handle_session_request(self.event(**changes), self.validator), 200,
                                    {"current": True, "expiresAt": "2027-02-01T14:00:00Z"})

    def test_non_empty_and_malformed_bodies_are_rejected_without_disclosure(self) -> None:
        invalid_bodies = (
            {"body": "private-request-body"},
            {"body": " \n\t"},
            {"body": "cHJpdmF0ZS1yZXF1ZXN0LWJvZHk=", "isBase64Encoded": True},
            {"body": 42},
            {"body": {"private": "request-body"}},
        )
        for changes in invalid_bodies:
            with self.subTest(changes=changes):
                with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
                    response = handle_session_request(self.event(**changes), self.validator)
                self.check_response(response, 400,
                                    {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})
                self.assertNotIn("private-request-body", json.dumps(response))
                self.assertNotIn("cHJpdmF0ZS1yZXF1ZXN0LWJvZHk=", json.dumps(response))
                log.assert_not_called()
                output.assert_not_called()

    def test_unknown_and_expired_sessions_with_body_and_query_remain_identical_401(self) -> None:
        invalid_request = {"body": "private-request-body", "rawQueryString": "unexpected=1"}
        baseline = handle_session_request(self.event({"X-Demo-Session": "unknown-reference"}), self.validator)
        unknown = handle_session_request(
            self.event({"X-Demo-Session": "unknown-reference"}, **invalid_request), self.validator,
        )
        self.clock.instant = self.expiration
        expired = handle_session_request(self.event(**invalid_request), self.validator)
        self.assertEqual(unknown, baseline)
        self.assertEqual(expired, baseline)
        self.check_response(expired, 401,
                            {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
        self.assertEqual(expired["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        self.assertNotIn("private-request-body", json.dumps(expired))

    def test_other_routes_are_not_served(self) -> None:
        validator = Mock(spec=SessionValidationService)
        for changes in ({"rawPath": "/api/orders"}, {"requestContext": {"http": {"method": "POST"}}}):
            response = handle_session_request(self.event(**changes), validator)
            self.check_response(response, 404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})
        validator.validate.assert_not_called()
