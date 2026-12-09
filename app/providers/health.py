"""Is the AI provider ready? Cached briefly: the panel asks every few seconds."""

import json
import os
import threading
import time
from urllib.request import urlopen

CACHE_SECONDS = 10
CHECK_TIMEOUT_SECONDS = 3

_lock = threading.Lock()
_cache = {"at": None, "models": None}


def default_model():
    return os.getenv("OLLAMA_MODEL", "qwen2.5-coder:3b")


def _installed_models():
    """Sorted installed model names, or None when Ollama does not answer."""
    base_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    try:
        with urlopen(f"{base_url}/api/tags", timeout=CHECK_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return sorted({item.get("name") for item in data.get("models", [])
                   if isinstance(item, dict) and item.get("name")})


def is_installed(model, installed):
    wanted = model if ":" in model else f"{model}:latest"
    return model in installed or wanted in installed


def _status(model, installed):
    result = {"provider": "ollama", "model": model}
    if installed is None:
        return {**result, "status": "offline", "models": [],
                "message": "Ollama is not responding at OLLAMA_URL."}
    result["models"] = list(installed)
    if not is_installed(model, installed):
        return {**result, "status": "model_missing",
                "message": f"Model {model} is not installed in Ollama (ollama pull {model})."}
    return {**result, "status": "ready", "message": f"Ollama ready with {model}."}


def check_ai_provider(force=False, model=None, provider=None):
    """{"provider", "status", "model", "models", "message"} for model (default OLLAMA_MODEL).

    status: ready/offline/model_missing/not_checked. provider: the task's provider
    (S7-05); None uses AI_PROVIDER.
    """
    provider = (provider or os.getenv("AI_PROVIDER", "mock")).lower()
    if provider != "ollama":
        return {"provider": provider, "status": "not_checked", "model": None, "models": [],
                "message": f"Provider {provider} has no readiness check."}
    with _lock:
        use_cache = (not force and _cache["at"] is not None
                     and time.monotonic() - _cache["at"] < CACHE_SECONDS)
        installed = _cache["models"]
    if not use_cache:
        installed = _installed_models()
        with _lock:
            _cache["at"], _cache["models"] = time.monotonic(), installed
    return _status(model or default_model(), installed)


def clear_cache():
    with _lock:
        _cache["at"] = _cache["models"] = None
