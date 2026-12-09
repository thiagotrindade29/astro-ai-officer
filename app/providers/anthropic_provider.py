"""Claude via the Anthropic API (S7-06): ANTHROPIC_API_KEY, ANTHROPIC_MODEL."""

import os

import anthropic

from app.agents.errors import (
    ConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)

DEFAULT_MODEL = "claude-opus-5-5"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models with a server-side refusal fallback ("default" routes by refusal category).
FALLBACK_MODELS = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5")


def default_model():
    return (os.getenv("ANTHROPIC_MODEL") or "").strip() or DEFAULT_MODEL


def _int_env(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _max_tokens(limits):
    """The larger of the call's limit and ANTHROPIC_MAX_TOKENS (16000): thinking counts
    against max_tokens, and the project limit (4096) exists to fit Ollama's context."""
    try:
        from_limits = int((limits or {}).get("max_tokens") or 0)
    except (TypeError, ValueError):
        from_limits = 0
    return max(from_limits, _int_env("ANTHROPIC_MAX_TOKENS", 16000))


def _timeout(limits):
    try:
        return float((limits or {}).get("timeout") or 0) or _int_env("ANTHROPIC_TIMEOUT", 600)
    except (TypeError, ValueError):
        return _int_env("ANTHROPIC_TIMEOUT", 600)


def _effort():
    value = (os.getenv("ANTHROPIC_EFFORT") or "high").strip().lower()
    return value if value in EFFORTS else "high"


def _uses_fallbacks(model):
    if (os.getenv("ANTHROPIC_FALLBACKS") or "true").strip().lower() in ("0", "false", "no"):
        return False
    return model.startswith(FALLBACK_MODELS)


def _text(message):
    return "".join(block.text for block in message.content if block.type == "text")


def generate_response(
    agent_name: str,
    instructions: str,
    task: str,
    agent_id: str,
    model: str,
    limits: dict | None = None,
):
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise ConfigurationFailure(
            "Provider credentials are not configured.",
            stage="provider_configuration",
            code="PROVIDER_CREDENTIALS_MISSING",
        )

    model = model or default_model()
    request = {
        "model": model,
        "max_tokens": _max_tokens(limits),
        "system": instructions,
        "messages": [{"role": "user", "content": task}],
        "output_config": {"effort": _effort()},
    }
    if _uses_fallbacks(model):
        request.update(betas=[FALLBACK_BETA], fallbacks="default")

    try:
        client = anthropic.Anthropic(api_key=api_key, timeout=_timeout(limits))
        # Streaming: long answers on a large max_tokens would hit HTTP timeouts otherwise.
        with client.beta.messages.stream(**request) as stream:
            message = stream.get_final_message()
    except anthropic.APITimeoutError as error:
        raise ProviderTimeoutFailure(
            "Provider request timed out.", stage="provider_request"
        ) from error
    except anthropic.APIConnectionError as error:
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except anthropic.APIStatusError as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.",
            stage="provider_request",
        ) from error

    if message.stop_reason == "refusal":
        raise ProviderRequestFailure(
            "Provider declined the request.", stage="provider_request",
            code="PROVIDER_REFUSAL",
        )
    return _text(message)
