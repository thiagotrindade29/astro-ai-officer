"""Ollama provider using the local Ollama chat API."""

import json
import http.client
import os
import socket
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.agents.errors import (
    ProviderConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)


_REQUEST_LOCK = threading.Lock()


def _settings():
    base_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:3b")
    try:
        timeout = float(os.getenv("OLLAMA_TIMEOUT", "600"))
        max_tokens = int(os.getenv("OLLAMA_MAX_TOKENS", "1200"))
        num_ctx = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
        if timeout <= 0 or max_tokens <= 0 or num_ctx <= 0:
            raise ValueError
    except ValueError as error:
        raise ProviderConfigurationFailure(
            "Ollama configuration is invalid.", stage="provider_configuration"
        ) from error
    if not base_url or not model:
        raise ProviderConfigurationFailure(
            "Ollama configuration is invalid.", stage="provider_configuration"
        )
    return base_url, model, timeout, max_tokens, num_ctx


def generate_response(agent_name, instructions, task, agent_id, model, limits=None):
    """limits: {"num_ctx", "max_tokens", "timeout"} overriding OLLAMA_* for this call (S7-04)."""
    base_url, configured_model, timeout, max_tokens, num_ctx = _settings()
    if limits:
        max_tokens = int(limits.get("max_tokens") or max_tokens)
        num_ctx = int(limits.get("num_ctx") or num_ctx)
        timeout = float(limits.get("timeout") or timeout)
    payload = json.dumps({
        "model": model or configured_model,
        "stream": False,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": task},
        ],
        "options": {"num_predict": max_tokens, "num_ctx": num_ctx},
    }).encode("utf-8")
    request = Request(
        f"{base_url}/api/chat", data=payload,
        headers={"Content-Type": "application/json"}, method="POST",
    )

    try:
        with _REQUEST_LOCK:
            with urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.", stage="provider_request"
        ) from error
    except (socket.timeout, TimeoutError) as error:
        raise ProviderTimeoutFailure(
            "Provider request timed out.", stage="provider_request"
        ) from error
    except (ConnectionError, http.client.HTTPException) as error:
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except URLError as error:
        if isinstance(error.reason, (socket.timeout, TimeoutError)):
            raise ProviderTimeoutFailure(
                "Provider request timed out.", stage="provider_request"
            ) from error
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.", stage="provider_request"
        ) from error

    try:
        content = result["message"]["content"]
    except (KeyError, TypeError) as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.", stage="provider_request"
        ) from error
    if not isinstance(content, str):
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.", stage="provider_request"
        )
    if not content.strip() or result.get("done_reason") == "length":
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.", stage="provider_request"
        )
    return content
