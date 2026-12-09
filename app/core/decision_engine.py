"""Pure decision recommendations for known execution failures."""


RETRY_ELIGIBLE = "RETRY_ELIGIBLE"
NEEDS_HUMAN = "NEEDS_HUMAN"
STOP = "STOP"


def decide(category, code):
    """Return a decision and short reason for a failure category and code.

    This is a recommendation only; it does not perform retries or other actions.
    """
    if category == "persistence":
        return STOP, "Persistence failed; state may be unreliable."

    if category == "orchestration" and code == "ORCHESTRATION_INTERRUPTED":
        return RETRY_ELIGIBLE, "A orquestração foi interrompida por reinício; pode ser refeita."

    if category == "quality":
        if code == "SANDBOX_TESTS_FAILED":
            return NEEDS_HUMAN, "Os testes pytest do código final continuam falhando."
        if code == "SANDBOX_NO_TESTS":
            return NEEDS_HUMAN, "O código Python final não tem testes pytest."
        if code == "SANDBOX_TIMEOUT":
            return NEEDS_HUMAN, "Os testes pytest do código final passaram do tempo limite."
        if code == "PROJECT_TESTS_CHANGED":
            return NEEDS_HUMAN, ("O engenheiro alterou ou apagou linhas de testes que já "
                                 "existiam no projeto; confira o diff antes de aplicar.")
        if code == "PROJECT_TESTS_NOT_COVERING":
            return NEEDS_HUMAN, ("Os testes novos também passam no projeto original, sem a "
                                 "mudança: eles não provam o que foi pedido.")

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
