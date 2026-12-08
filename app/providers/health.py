"""Is the AI provider ready? Cached briefly: the panel asks every few seconds."""

import json
import os
import threading
import time
from urllib.request import urlopen

CACHE_SECONDS = 10
CHECK_TIMEOUT_SECONDS = 3

_lock = threading.Lock()
_cache = {"at": None, "result": None}


def _ollama_status():
    base_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:3b")
    result = {"provider": "ollama", "model": model}
    try:
        with urlopen(f"{base_url}/api/tags", timeout=CHECK_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return {**result, "status": "offline",
                "message": "Ollama is not responding at OLLAMA_URL."}
    names = {item.get("name") for item in data.get("models", []) if isinstance(item, dict)}
    wanted = model if ":" in model else f"{model}:latest"
    if model not in names and wanted not in names:
        return {**result, "status": "model_missing",
                "message": f"Model {model} is not installed in Ollama (ollama pull {model})."}
    return {**result, "status": "ready", "message": f"Ollama ready with {model}."}


def check_ai_provider(force=False):
    """{"provider", "status", "model", "message"}; status ready/offline/model_missing/not_checked."""
    provider = os.getenv("AI_PROVIDER", "mock").lower()
    if provider != "ollama":
        return {"provider": provider, "status": "not_checked", "model": None,
                "message": f"Provider {provider} has no readiness check."}
    with _lock:
        fresh = (_cache["at"] is not None
                 and time.monotonic() - _cache["at"] < CACHE_SECONDS)
        if fresh and not force:
            return dict(_cache["result"])
    result = _ollama_status()
    with _lock:
        _cache["at"], _cache["result"] = time.monotonic(), result
    return dict(result)


def clear_cache():
    with _lock:
        _cache["at"] = _cache["result"] = None
