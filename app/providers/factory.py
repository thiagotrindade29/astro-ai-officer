
import os

from app.providers import mock_provider
from app.providers import openai_provider


def get_provider():
    provider_name = os.getenv(
        "AI_PROVIDER",
        "mock"
    ).lower()

    if provider_name == "mock":
        return mock_provider.generate_response

    if provider_name == "openai":
        return openai_provider.generate_response

    raise ValueError(
        f"Unsupported AI provider: {provider_name}"
    )
