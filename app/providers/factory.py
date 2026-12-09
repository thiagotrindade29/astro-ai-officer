
import os

from app.providers import anthropic_provider
from app.providers import mock_provider
from app.providers import openai_provider
from app.providers import ollama_provider
from app.providers import openrouter_provider
from app.providers import qwen_provider
from app.agents.errors import ProviderConfigurationFailure


def get_provider(name=None):
    """The provider function for name (mock/ollama/openai/anthropic/qwen/openrouter); None uses AI_PROVIDER."""
    provider_name = (name or os.getenv("AI_PROVIDER", "mock")).lower()

    if provider_name == "mock":
        return mock_provider.generate_response

    if provider_name == "openai":
        return openai_provider.generate_response

    if provider_name == "ollama":
        return ollama_provider.generate_response

    if provider_name == "anthropic":
        return anthropic_provider.generate_response

    if provider_name == "qwen":
        return qwen_provider.generate_response

    if provider_name == "openrouter":
        return openrouter_provider.generate_response

    raise ProviderConfigurationFailure(
        "The configured AI provider is not supported.",
        stage="provider_resolution",
        code="PROVIDER_UNSUPPORTED",
    )
