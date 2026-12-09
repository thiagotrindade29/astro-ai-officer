"""Qwen via Alibaba Cloud Model Studio (S7-07), through its OpenAI-compatible API.

QWEN_API_KEY (a Model Studio key), QWEN_BASE_URL (default: the Singapore endpoint),
QWEN_MODEL (default qwen3.7-plus). Every call is priced and counted in ai_budget.
"""

import os

import openai
from openai import OpenAI

from app.agents.errors import (
    ConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)
from app.core import ai_budget

DEFAULT_BASE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "qwen3.7-plus"


def default_model():
    return (os.getenv("QWEN_MODEL") or "").strip() or DEFAULT_MODEL


def _int_env(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _max_tokens(limits):
    """The larger of the call's limit and QWEN_MAX_TOKENS (8192): a whole changed file
    must fit in the answer."""
    try:
        from_limits = int((limits or {}).get("max_tokens") or 0)
    except (TypeError, ValueError):
        from_limits = 0
    return max(from_limits, _int_env("QWEN_MAX_TOKENS", 8192))


def _timeout(limits):
    try:
        return float((limits or {}).get("timeout") or 0) or _int_env("QWEN_TIMEOUT", 600)
    except (TypeError, ValueError):
        return _int_env("QWEN_TIMEOUT", 600)


def _thinking():
    """QWEN_THINKING=true/false sends enable_thinking; empty keeps the model's default."""
    value = (os.getenv("QWEN_THINKING") or "").strip().lower()
    if value in ("1", "true", "yes"):
        return {"enable_thinking": True}
    if value in ("0", "false", "no"):
        return {"enable_thinking": False}
    return {}


def generate_response(
    agent_name: str,
    instructions: str,
    task: str,
    agent_id: str,
    model: str,
    limits: dict | None = None,
):
    api_key = os.getenv("QWEN_API_KEY")
    if not api_key:
        raise ConfigurationFailure(
            "Provider credentials are not configured.",
            stage="provider_configuration",
            code="PROVIDER_CREDENTIALS_MISSING",
        )
    model = model or default_model()
    ai_budget.check()

    request = {
        "model": model,
        "messages": [{"role": "system", "content": instructions},
                     {"role": "user", "content": task}],
        "max_tokens": _max_tokens(limits),
    }
    if _thinking():
        request["extra_body"] = _thinking()

    try:
        client = OpenAI(api_key=api_key, timeout=_timeout(limits),
                        base_url=(os.getenv("QWEN_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"))
        response = client.chat.completions.create(**request)
    except openai.APITimeoutError as error:
        raise ProviderTimeoutFailure(
            "Provider request timed out.", stage="provider_request"
        ) from error
    except openai.APIConnectionError as error:
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except openai.APIStatusError as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.",
            stage="provider_request",
        ) from error

    usage = getattr(response, "usage", None)
    if usage is not None:
        ai_budget.record("qwen", model, usage.prompt_tokens or 0, usage.completion_tokens or 0)
    choice = response.choices[0] if response.choices else None
    return (choice.message.content or "") if choice else ""
