import unittest

from app.core.decision_engine import decide


class DecisionEngineTests(unittest.TestCase):
    def test_existing_failure_codes(self):
        cases = (
            ("agent_execution", "AGENT_UNEXPECTED_ERROR", "NEEDS_HUMAN"),
            ("configuration", "CONFIGURATION_INVALID", "NEEDS_HUMAN"),
            ("provider", "PROVIDER_UNAVAILABLE", "NEEDS_HUMAN"),
            ("persistence", "EXECUTION_PERSISTENCE_FAILED", "STOP"),
            ("provider", "PROVIDER_TIMEOUT", "RETRY_ELIGIBLE"),
            ("provider", "PROVIDER_COMMUNICATION_ERROR", "RETRY_ELIGIBLE"),
            ("provider", "PROVIDER_REQUEST_REJECTED", "NEEDS_HUMAN"),
        )
        for category, code, expected_decision in cases:
            with self.subTest(code=code):
                decision, reason = decide(category, code)
                self.assertEqual(decision, expected_decision)
                self.assertTrue(reason)

    def test_unknown_code_needs_human(self):
        self.assertEqual(
            decide("provider", "UNKNOWN_CODE"),
            ("NEEDS_HUMAN", "Failure is unmapped and requires review."),
        )


if __name__ == "__main__":
    unittest.main()
