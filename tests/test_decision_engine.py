import unittest

from app.core.decision_engine import decide


class DecisionEngineTests(unittest.TestCase):
    def test_existing_failure_codes(self):
        cases = (
            ("agent_execution", "AGENT_UNEXPECTED_ERROR", "NEEDS_HUMAN"),
            ("configuration", "CONFIGURATION_INVALID", "NEEDS_HUMAN"),
            ("provider", "PROVIDER_UNAVAILABLE", "NEEDS_HUMAN"),
            ("persistence", "EXECUTION_PERSISTENCE_FAILED", "STOP"),
            ("persistence", "PLAN_PERSIST_FAILED", "STOP"),
            ("persistence", "TASK_PLAN_START_FAILED", "STOP"),
            ("persistence", "TERMINAL_FAILURE_PERSIST_FAILED", "STOP"),
            ("persistence", "UNKNOWN_PERSISTENCE_CODE", "STOP"),
            ("provider", "PROVIDER_TIMEOUT", "RETRY_ELIGIBLE"),
            ("provider", "PROVIDER_COMMUNICATION_ERROR", "RETRY_ELIGIBLE"),
            ("provider", "PROVIDER_REQUEST_REJECTED", "NEEDS_HUMAN"),
            ("quality", "SANDBOX_TESTS_FAILED", "NEEDS_HUMAN"),
            ("quality", "SANDBOX_TIMEOUT", "NEEDS_HUMAN"),
            ("quality", "SANDBOX_NO_TESTS", "NEEDS_HUMAN"),
            ("orchestration", "ORCHESTRATION_INTERRUPTED", "RETRY_ELIGIBLE"),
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
