"""Typed, sanitized failures shared by the Runner and Orchestrator."""


class ExecutionFailure(Exception):
    category = "agent_execution"
    code = "AGENT_UNEXPECTED_ERROR"

    def __init__(self, message, *, stage, execution_id=None, category=None, code=None):
        self.category = category or type(self).category
        self.code = code or type(self).code
        self.stage = stage
        self.execution_id = execution_id
        # This message is safe to persist and return through existing APIs.
        self.safe_message = message
        super().__init__(message)


class ConfigurationFailure(ExecutionFailure):
    category = "configuration"
    code = "CONFIGURATION_INVALID"


class ProviderFailure(ExecutionFailure):
    category = "provider"
    code = "PROVIDER_UNAVAILABLE"


class PersistenceFailure(ExecutionFailure):
    category = "persistence"
    code = "EXECUTION_PERSISTENCE_FAILED"


class ProviderConfigurationFailure(ConfigurationFailure):
    pass


class ProviderTimeoutFailure(ProviderFailure):
    code = "PROVIDER_TIMEOUT"


class ProviderUnavailableFailure(ProviderFailure):
    code = "PROVIDER_COMMUNICATION_ERROR"


class ProviderRequestFailure(ProviderFailure):
    code = "PROVIDER_REQUEST_REJECTED"
