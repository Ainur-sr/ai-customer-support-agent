"""Offline tests for secure demo session reference generation."""

import unittest
from unittest.mock import patch

from backend.session_reference import generate_session_reference


class TestGenerateSessionReference(unittest.TestCase):
    def test_uses_32_random_bytes_and_returns_generated_reference(self) -> None:
        reference = "synthetic-generated-reference"
        with patch("backend.session_reference.secrets.token_urlsafe", return_value=reference) as generator:
            result = generate_session_reference()

        generator.assert_called_once_with(32)
        self.assertEqual(result, reference)

    def test_does_not_log_or_print_generated_reference(self) -> None:
        reference = "synthetic-generated-reference"
        with (
            patch("backend.session_reference.secrets.token_urlsafe", return_value=reference),
            patch("logging.Logger._log") as log,
            patch("builtins.print") as print_output,
        ):
            self.assertEqual(generate_session_reference(), reference)

        log.assert_not_called()
        print_output.assert_not_called()