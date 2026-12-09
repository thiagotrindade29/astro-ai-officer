"""Monthly spend of paid AI calls and its ceiling (S7-07).

Each call's tokens are priced and summed per month in ai_usage.json, next to the database.
ASTRO_AI_BUDGET_USD is the ceiling: from 80% on, a warning in the log; at 100%, new calls
fail with PROVIDER_BUDGET_EXCEEDED before spending anything. Empty = no ceiling (still counted).
"""

import json
import logging
import os
import threading
from datetime import datetime, timezone

from app.agents.errors import ConfigurationFailure
from app.memory import storage

logger = logging.getLogger(__name__)
WARN_AT = 0.8

# USD per million tokens (input, output), Model Studio Singapore list prices for requests
# under 256K input tokens. Thinking-mode output of qwen-plus costs more: see QWEN_PRICE_*.
PRICES = {
    "qwen3.8-flash": (0.15, 0.47),
    "qwen3.7-flash": (0.10, 0.40),
    "qwen3.5-flash": (0.10, 0.40),
    "qwen-flash": (0.05, 0.40),
    "qwen3.7-plus": (0.40, 1.60),
    "qwen3.6-plus": (0.50, 3.00),
    "qwen3.5-plus": (0.40, 2.40),
    "qwen-plus": (0.40, 1.20),
    "qwen3-coder-flash": (0.50, 2.50),
    "qwen3.8-max": (2.00, 6.00),
    "qwen3.7-max": (2.50, 7.50),
    "qwen-max": (1.60, 6.40),
}
UNKNOWN_PRICE = (2.50, 7.50)  # the dearest listed text model: never under-count

_lock = threading.Lock()


def _usage_path():
    return storage.DB_PATH.parent / "ai_usage.json"


def _month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def budget_usd():
    try:
        value = float((os.getenv("ASTRO_AI_BUDGET_USD") or "").strip() or 0)
    except ValueError:
        return None
    return value if value > 0 else None


def price(model):
    """(input, output) USD per million tokens; QWEN_PRICE_INPUT/OUTPUT override."""
    base = PRICES.get(model) or next(
        (value for name, value in PRICES.items() if model.startswith(f"{name}-")), UNKNOWN_PRICE)
    try:
        return (float(os.getenv("QWEN_PRICE_INPUT") or base[0]),
                float(os.getenv("QWEN_PRICE_OUTPUT") or base[1]))
    except ValueError:
        return base


def _load():
    try:
        return json.loads(_usage_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def summary():
    """{"month", "spent_usd", "budget_usd", "percent", "calls", "input_tokens",
    "output_tokens", "models"} for the current month."""
    month = _load().get(_month(), {})
    spent, budget = round(month.get("cost_usd", 0.0), 6), budget_usd()
    return {
        "month": _month(), "spent_usd": spent, "budget_usd": budget,
        "percent": round(100 * spent / budget, 1) if budget else None,
        "calls": month.get("calls", 0), "input_tokens": month.get("input_tokens", 0),
        "output_tokens": month.get("output_tokens", 0), "models": month.get("models", {}),
    }


def check():
    """Fail before a paid call once this month's spend reached ASTRO_AI_BUDGET_USD."""
    state = summary()
    if state["budget_usd"] and state["spent_usd"] >= state["budget_usd"]:
        logger.error("ai_budget_exceeded spent_usd=%.4f budget_usd=%.2f",
                     state["spent_usd"], state["budget_usd"])
        raise ConfigurationFailure(
            f"Monthly AI budget reached (US$ {state['spent_usd']:.4f} of "
            f"US$ {state['budget_usd']:.2f}); raise ASTRO_AI_BUDGET_USD to continue.",
            stage="provider_budget", code="PROVIDER_BUDGET_EXCEEDED",
        )


def record(provider, model, input_tokens, output_tokens, cost=None):
    """Add one call to this month's total; returns the cost of the call in USD.

    cost: what the provider itself charged (OpenRouter reports it); None prices the tokens."""
    if cost is None:
        input_price, output_price = price(model)
        cost = (input_tokens * input_price + output_tokens * output_price) / 1_000_000
    with _lock:
        data = _load()
        month = data.setdefault(_month(), {})
        for key, value in (("calls", 1), ("input_tokens", input_tokens),
                           ("output_tokens", output_tokens), ("cost_usd", cost)):
            month[key] = month.get(key, 0) + value
        per_model = month.setdefault("models", {}).setdefault(f"{provider}/{model}", {})
        per_model["calls"] = per_model.get("calls", 0) + 1
        per_model["cost_usd"] = per_model.get("cost_usd", 0) + cost
        path = _usage_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    state = summary()
    logger.info("ai_usage provider=%s model=%s input_tokens=%s output_tokens=%s cost_usd=%.5f "
                "month_usd=%.4f", provider, model, input_tokens, output_tokens, cost,
                state["spent_usd"])
    if state["budget_usd"] and state["spent_usd"] >= WARN_AT * state["budget_usd"]:
        logger.warning("ai_budget_warning spent_usd=%.4f budget_usd=%.2f percent=%.1f",
                       state["spent_usd"], state["budget_usd"], state["percent"])
    return cost
