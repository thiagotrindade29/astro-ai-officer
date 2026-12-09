"""OpenRouter (S7-08): one key and one OpenAI-compatible API for many models, some free.

OPENROUTER_API_KEY, OPENROUTER_MODEL (default: a free model) and OPENROUTER_FALLBACKS (other
models OpenRouter tries in the same call when the first is rate-limited, down or refuses).
Free now, paid later: put a paid model in OPENROUTER_MODEL and nothing else changes.

Every call goes into ai_budget with the cost OpenRouter reports (zero for :free models), so
ASTRO_AI_BUDGET_USD also caps the paid models.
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

BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
# Only free models: when OpenRouter falls back to a paid model, the call is billed.
# Not openrouter/free: it may pick a tiny model (seen: a 1.7B one) that writes poor code.
DEFAULT_FALLBACKS = ("nvidia/nemotron-3.5-super-vl:free",)
# Shown in OpenRouter's activity page; says nothing about the user.
APP_HEADERS = {"X-Title": "Astro AI Officer"}


def default_model():
    return (os.getenv("OPENROUTER_MODEL") or "").strip() or DEFAULT_MODEL


def fallbacks(model):
    """OPENROUTER_FALLBACKS (comma-separated; "none" turns them off) without the main model."""
    value = os.getenv("OPENROUTER_FALLBACKS")
    if value is None or not value.strip():
        names = DEFAULT_FALLBACKS
    elif value.strip().lower() in ("none", "false", "0"):
        names = ()
    else:
        names = [name.strip() for name in value.split(",") if name.strip()]
    return [name for name in dict.fromkeys(names) if name != model]


def _int_env(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _max_tokens(limits):
    """The larger of the call's limit and OPENROUTER_MAX_TOKENS (8192): a whole changed file
    must fit in the answer."""
    try:
        from_limits = int((limits or {}).get("max_tokens") or 0)
    except (TypeError, ValueError):
        from_limits = 0
    return max(from_limits, _int_env("OPENROUTER_MAX_TOKENS", 8192))


def _timeout(limits):
    try:
        return float((limits or {}).get("timeout") or 0) or _int_env("OPENROUTER_TIMEOUT", 600)
    except (TypeError, ValueError):
        return _int_env("OPENROUTER_TIMEOUT", 600)


def _cost(usage, model):
    """What OpenRouter charged; free models cost nothing; otherwise price the tokens."""
    reported = getattr(usage, "cost", None)
    if isinstance(reported, (int, float)):
        return float(reported)
    if model.endswith(":free") or model == "openrouter/free":
        return 0.0
    return None


def generate_response(
    agent_name: str,
    instructions: str,
    task: str,
    agent_id: str,
    model: str,
    limits: dict | None = None,
):
    api_key = os.getenv("OPENROUTER_API_KEY")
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
    others = fallbacks(model)
    if others:
        request["extra_body"] = {"models": [model, *others]}

    try:
        client = OpenAI(api_key=api_key, timeout=_timeout(limits), base_url=BASE_URL,
                        default_headers=APP_HEADERS)
        response = client.chat.completions.create(**request)
    except openai.APITimeoutError as error:
        raise ProviderTimeoutFailure(
            "Provider request timed out.", stage="provider_request"
        ) from error
    except openai.APIConnectionError as error:
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except openai.RateLimitError as error:
        raise ProviderUnavailableFailure(
            "Provider rate limit reached (free models: 20 per minute, 50 or 1000 per day).",
            stage="provider_request",
        ) from error
    except openai.APIStatusError as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.",
            stage="provider_request",
        ) from error

    used = getattr(response, "model", None) or model  # the fallback that answered, if any
    usage = getattr(response, "usage", None)
    if usage is not None:
        ai_budget.record("openrouter", used, usage.prompt_tokens or 0,
                         usage.completion_tokens or 0, cost=_cost(usage, used))
    choice = response.choices[0] if response.choices else None
    return (choice.message.content or "") if choice else ""
