"""Check the offline walkthrough and its output without external connections."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from scripts.demo_order_lookup import main


class TestDemoOrderLookup(unittest.TestCase):
    def test_walkthrough_runs_without_network_and_omits_credentials(self) -> None:
        output, errors = io.StringIO(), io.StringIO()
        references = ("synthetic-demo-first-reference", "synthetic-demo-second-reference")
        token = "a" * 43
        with (redirect_stdout(output), redirect_stderr(errors),
              patch("backend.session_creation.generate_session_reference", side_effect=references),
              patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=token),
              patch("socket.socket", side_effect=AssertionError("Unexpected network access"))):
            self.assertEqual(main(), 0)

        self.assertEqual(errors.getvalue(), "")
        report = json.loads(output.getvalue())
        self.assertEqual(report, {
            "mode": "in-memory", "syntheticData": True, "requestedAt": "2027-01-01T12:00:00Z",
            "thresholdHours": 48, "sessionCreationStatus": 201, "sessionReadStatus": 200,
            "orderPageStatuses": [200, 200],
            "orders": [
                {"product": "Synthetic headphones A", "deliveryEstimate": "2027-01-03T12:00:00Z",
                 "deliveryCondition": "NOT_MET"},
                {"product": "Synthetic headphones B", "deliveryEstimate": "2027-01-04T12:00:00Z",
                 "deliveryCondition": "MET"},
            ],
            "selectedProduct": "Synthetic headphones B", "selectedOrderStatus": 200,
            "foreignOrderStatus": 404, "missingOrderStatus": 404,
            "expiredSessionStatus": 401, "unknownSessionStatus": 401,
        })
        for private in (*references, token, "demo-session-", "demo-customer-", "SESSION#", "CUSTOMER#"):
            self.assertNotIn(private, output.getvalue())

    def test_failure_returns_nonzero_without_exposing_exception_details(self) -> None:
        output, errors = io.StringIO(), io.StringIO()
        private = "synthetic-private-error-details"
        with (redirect_stdout(output), redirect_stderr(errors),
              patch("scripts.demo_order_lookup.compose_session_api", side_effect=RuntimeError(private))):
            self.assertEqual(main(), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(),
                         "Local order walkthrough failed. Run the offline tests for details.\n")
        self.assertNotIn(private, errors.getvalue())
