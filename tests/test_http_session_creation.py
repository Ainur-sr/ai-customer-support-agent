"""Offline tests for the local HTTP session-creation adapter."""

import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.http_session_creation import MAX_BASE64_CHARS, MAX_BODY_BYTES, handle_session_creation_request
from backend.session_creation import SessionCreationResult, SessionCreationService


class TestHttpSessionCreation(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-created-reference"
        self.creator = Mock(spec=SessionCreationService)
        self.creator.create_session_details.return_value = SessionCreationResult(
            self.reference, datetime(2027, 2, 1, 16, tzinfo=timezone(timedelta(hours=2))),
        )

    def event(self, **changes: object) -> dict:
        event = {"requestContext": {"http": {"method": "POST"}},
                 "rawPath": "/api/sessions", "rawQueryString": "", "body": "{}"}
        event.update(changes)
        return event

    def check_response(self, response: dict, status: int, body: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), body)
        self.assertEqual(response["headers"], {
            "Content-Type": "application/json", "Cache-Control": "no-store",
        })
        serialized = json.dumps(response)
        for private in ("internal-session-id", "internal-customer-id", "SESSION#", "CUSTOMER#",
                        "private-database-key", "reference-digest"):
            self.assertNotIn(private, serialized)

    def test_plain_and_base64_empty_objects_create_once_each(self) -> None:
        for changes in ({"body": " {} \n"},
                        {"body": base64.b64encode(b"{}").decode("ascii"), "isBase64Encoded": True}):
            with self.subTest(changes=changes):
                self.creator.reset_mock()
                with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
                    response = handle_session_creation_request(self.event(**changes), self.creator)
                self.check_response(response, 201, {
                    "sessionReference": self.reference, "expiresAt": "2027-02-01T14:00:00Z",
                })
                self.assertEqual(set(json.loads(response["body"])), {"sessionReference", "expiresAt"})
                self.creator.create_session_details.assert_called_once_with()
                log.assert_not_called()
                output.assert_not_called()

    def test_invalid_requests_never_create_or_disclose_input(self) -> None:
        invalid = (
            {"body": None}, {"body": ""}, {"body": "not-json-private-request-body"},
            {"body": "{"}, {"body": "null"}, {"body": "[]"}, {"body": "42"},
            {"body": '"private-request-body"'}, {"body": '{"internal-session-id":"private-database-key"}'},
            {"body": 42}, {"body": {}},
            {"body": "%%%", "isBase64Encoded": True},
            {"body": "e30", "isBase64Encoded": True},
            {"body": "é==", "isBase64Encoded": True},
            {"body": base64.b64encode(b"\xff").decode("ascii"), "isBase64Encoded": True},
            {"body": "{}", "isBase64Encoded": "true"},
            {"rawQueryString": "unexpected=1"},
            {"queryStringParameters": {"unexpected": "1"}},
            {"body": " " * (MAX_BODY_BYTES + 1) + "{}"},
            {"body": "é" * (MAX_BODY_BYTES // 2 + 1)},
            {"body": "A" * (MAX_BODY_BYTES + 1), "isBase64Encoded": True},
        )
        for changes in invalid:
            with self.subTest(changes=str(changes)[:80]):
                self.creator.reset_mock()
                with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
                    response = handle_session_creation_request(self.event(**changes), self.creator)
                self.check_response(response, 400, {
                    "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
                })
                self.assertNotIn(self.reference, json.dumps(response))
                self.assertNotIn("private-request-body", json.dumps(response))
                self.creator.create_session_details.assert_not_called()
                log.assert_not_called()
                output.assert_not_called()

        self.creator.reset_mock()
        event = self.event()
        del event["body"]
        self.check_response(handle_session_creation_request(event, self.creator), 400, {
            "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
        })
        self.creator.create_session_details.assert_not_called()

    def test_plain_body_byte_boundary(self) -> None:
        for size, status in ((MAX_BODY_BYTES, 201), (MAX_BODY_BYTES + 1, 400)):
            with self.subTest(size=size):
                self.creator.reset_mock()
                body = " " * (size - 2) + "{}"
                self.assertEqual(len(body.encode("utf-8")), size)
                if status == 201:
                    response = handle_session_creation_request(self.event(body=body), self.creator)
                    self.check_response(response, 201, {
                        "sessionReference": self.reference, "expiresAt": "2027-02-01T14:00:00Z",
                    })
                    self.creator.create_session_details.assert_called_once_with()
                else:
                    with patch("backend.http_session_creation.json.loads") as parse:
                        response = handle_session_creation_request(self.event(body=body), self.creator)
                    self.check_response(response, 400, {
                        "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
                    })
                    parse.assert_not_called()
                    self.creator.create_session_details.assert_not_called()

    def test_obviously_oversized_plain_body_is_rejected_before_encoding(self) -> None:
        class UnencodableBody(str):
            def encode(self, encoding: str = "utf-8", errors: str = "strict") -> bytes:
                raise AssertionError("Oversized body must not be encoded")

        body = UnencodableBody(" " * (MAX_BODY_BYTES - 1) + "{}")
        self.assertEqual(len(body), MAX_BODY_BYTES + 1)
        with patch("backend.http_session_creation.json.loads") as parse:
            response = handle_session_creation_request(self.event(body=body), self.creator)
        self.check_response(response, 400, {
            "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
        })
        parse.assert_not_called()
        self.creator.create_session_details.assert_not_called()

    def test_base64_decoded_body_byte_boundary(self) -> None:
        self.assertEqual(MAX_BASE64_CHARS, 5464)
        for size, status in ((MAX_BODY_BYTES, 201), (MAX_BODY_BYTES + 1, 400)):
            with self.subTest(decoded_bytes=size):
                self.creator.reset_mock()
                body = base64.b64encode(b" " * (size - 2) + b"{}").decode("ascii")
                self.assertEqual(len(body), MAX_BASE64_CHARS)
                response = handle_session_creation_request(
                    self.event(body=body, isBase64Encoded=True), self.creator,
                )
                if status == 201:
                    self.check_response(response, 201, {
                        "sessionReference": self.reference, "expiresAt": "2027-02-01T14:00:00Z",
                    })
                    self.creator.create_session_details.assert_called_once_with()
                else:
                    self.check_response(response, 400, {
                        "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
                    })
                    self.creator.create_session_details.assert_not_called()

    def test_base64_encoded_length_is_checked_before_decoding(self) -> None:
        body = base64.b64encode(b" " * 4099).decode("ascii")
        self.assertGreater(len(body), MAX_BASE64_CHARS)
        with patch("backend.http_session_creation.base64.b64decode") as decode:
            response = handle_session_creation_request(self.event(body=body, isBase64Encoded=True), self.creator)
        self.check_response(response, 400, {
            "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
        })
        decode.assert_not_called()
        self.creator.create_session_details.assert_not_called()

    def test_plain_non_ascii_body_uses_utf8_bytes_not_character_count(self) -> None:
        body = '{"é":0}' + " " * (MAX_BODY_BYTES - len('{"é":0}'))
        self.assertEqual(len(body), MAX_BODY_BYTES)
        self.assertEqual(len(body.encode("utf-8")), MAX_BODY_BYTES + 1)
        with patch("backend.http_session_creation.json.loads") as parse:
            response = handle_session_creation_request(self.event(body=body), self.creator)
        self.check_response(response, 400, {
            "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
        })
        parse.assert_not_called()
        self.creator.create_session_details.assert_not_called()

    def test_storage_exception_with_reference_does_not_leak_or_retry(self) -> None:
        self.creator.create_session_details.side_effect = RuntimeError(
            f"uncertain write: {self.reference} internal-session-id private-database-key reference-digest"
        )
        with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
            response = handle_session_creation_request(self.event(), self.creator)
        self.check_response(response, 503, {
            "error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."},
        })
        self.assertNotIn(self.reference, json.dumps(response))
        self.creator.create_session_details.assert_called_once_with()
        log.assert_not_called()
        output.assert_not_called()

    def test_other_routes_do_not_create(self) -> None:
        for changes in ({"rawPath": "/api/session"},
                        {"requestContext": {"http": {"method": "GET"}}}):
            with self.subTest(changes=changes):
                self.check_response(handle_session_creation_request(self.event(**changes), self.creator),
                                    404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})
        self.creator.create_session_details.assert_not_called()
