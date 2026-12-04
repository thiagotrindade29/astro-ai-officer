"""Pure decision recommendations for known execution failures."""


RETRY_ELIGIBLE = "RETRY_ELIGIBLE"
NEEDS_HUMAN = "NEEDS_HUMAN"
STOP = "STOP"


def decide(category, code):
    """Return a decision and short reason for a failure category and code.

    This is a recommendation only; it does not perform retries or other actions.
    """
    if category == "persistence" and code == "EXECUTION_PERSISTENCE_FAILED":
        return STOP, "Persistence failed; state may be unreliable."

    if category == "provider":
        if code == "PROVIDER_TIMEOUT":
            return RETRY_ELIGIBLE, "Provider request timed out."
        if code == "PROVIDER_COMMUNICATION_ERROR":
            return RETRY_ELIGIBLE, "Provider communication failed."
        if code == "PROVIDER_REQUEST_REJECTED":
            return NEEDS_HUMAN, "Provider rejected the request."

    if category == "configuration" and code == "CONFIGURATION_INVALID":
        return NEEDS_HUMAN, "Configuration is invalid."

    if category == "agent_execution" and code == "AGENT_UNEXPECTED_ERROR":
        return NEEDS_HUMAN, "Failure is unexpected and requires review."

    return NEEDS_HUMAN, "Failure is unmapped and requires review."
