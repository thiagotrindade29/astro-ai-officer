"""S7-08: OpenRouter as a provider (free models now, paid later), counted in ai_budget."""

from types import SimpleNamespace
from unittest import mock

import httpx
import openai
import pytest

from app.agents.errors import (
    ConfigurationFailure,
    ProviderRequestFailure,
    ProviderUnavailableFailure,
)
from app.core import ai_budget, projects
from app.memory import storage
from app.providers import factory, openrouter_provider


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    for name in ("ASTRO_AI_BUDGET_USD", "OPENROUTER_MODEL", "OPENROUTER_FALLBACKS",
                 "OPENROUTER_MAX_TOKENS", "OPENROUTER_TIMEOUT", "QWEN_PRICE_INPUT",
                 "QWEN_PRICE_OUTPUT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    return tmp_path


def _response(text="ok", model=None, prompt=1000, completion=500, cost=None):
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)
    if cost is not None:
        usage.cost = cost
    return SimpleNamespace(
        model=model, usage=usage,
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class FakeOpenAI:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.requests, self.options = answer, error, [], None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def __call__(self, **options):
        self.options = options
        return self

    def _create(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.answer


def _call(client, model=None, limits=None):
    with mock.patch.object(openrouter_provider, "OpenAI", client):
        return openrouter_provider.generate_response(
            agent_name="E", instructions="regras", task="faça", agent_id="software_engineer",
            model=model, limits=limits)


def _status_error(cls, status):
    return cls("erro", response=httpx.Response(status, request=httpx.Request("POST", "https://x")),
               body=None)


def test_free_model_with_free_fallbacks_costs_nothing(env):
    client = FakeOpenAI(_response("### FILE: a.py", model="google/gemma-4-31b-it:free",
                                  prompt=100_000, completion=20_000))
    assert _call(client, limits={"max_tokens": 4096, "timeout": 3600}) == "### FILE: a.py"
    request = client.requests[0]
    assert request["model"] == openrouter_provider.DEFAULT_MODEL
    assert request["messages"] == [{"role": "system", "content": "regras"},
                                   {"role": "user", "content": "faça"}]
    assert request["max_tokens"] == 8192
    assert request["extra_body"] == {"models": [openrouter_provider.DEFAULT_MODEL,
                                                *openrouter_provider.DEFAULT_FALLBACKS]}
    assert all(name.endswith(":free") or name == "openrouter/free"
               for name in request["extra_body"]["models"])
    assert client.options == {"api_key": "test-key", "timeout": 3600,
                              "base_url": openrouter_provider.BASE_URL,
                              "default_headers": openrouter_provider.APP_HEADERS}

    state = ai_budget.summary()
    assert (state["spent_usd"], state["calls"], state["input_tokens"]) == (0, 1, 100_000)
    # the model that actually answered (a fallback) is the one recorded
    assert state["models"]["openrouter/google/gemma-4-31b-it:free"]["calls"] == 1


def test_paid_model_uses_the_cost_openrouter_reports(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "qwen/qwen3-coder")
    monkeypatch.setenv("OPENROUTER_FALLBACKS", "none")
    client = FakeOpenAI(_response(model="qwen/qwen3-coder", cost=0.0123))
    _call(client)
    assert client.requests[0]["model"] == "qwen/qwen3-coder"
    assert "extra_body" not in client.requests[0]
    assert ai_budget.summary()["spent_usd"] == pytest.approx(0.0123)

    # no reported cost on a paid model: priced at the dearest known rate, never zero
    _call(FakeOpenAI(_response(model="qwen/qwen3-coder", prompt=1_000_000, completion=0)))
    assert ai_budget.summary()["spent_usd"] == pytest.approx(0.0123 + 2.50)


def test_fallbacks_from_the_environment(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_FALLBACKS", " a:free , b:free,a:free ")
    assert openrouter_provider.fallbacks("a:free") == ["b:free"]
    assert openrouter_provider.fallbacks("x") == ["a:free", "b:free"]


def test_budget_blocks_paid_calls(env, monkeypatch):
    monkeypatch.setenv("ASTRO_AI_BUDGET_USD", "0.01")
    client = FakeOpenAI(_response(model="qwen/qwen3-coder", cost=0.02))
    _call(client, model="qwen/qwen3-coder")
    with pytest.raises(ConfigurationFailure) as blocked:
        _call(client, model="qwen/qwen3-coder")
    assert blocked.value.code == "PROVIDER_BUDGET_EXCEEDED"
    assert len(client.requests) == 1


def test_missing_key_rate_limit_and_rejection(env, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ConfigurationFailure) as missing:
        _call(FakeOpenAI(_response()))
    assert missing.value.code == "PROVIDER_CREDENTIALS_MISSING"

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with pytest.raises(ProviderUnavailableFailure):
        _call(FakeOpenAI(error=_status_error(openai.RateLimitError, 429)))
    with pytest.raises(ProviderRequestFailure):
        _call(FakeOpenAI(error=_status_error(openai.BadRequestError, 400)))
    assert ai_budget.summary()["calls"] == 0


def test_wiring(env, monkeypatch):
    assert factory.get_provider("openrouter") is openrouter_provider.generate_response
    assert openrouter_provider.default_model() == openrouter_provider.DEFAULT_MODEL
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("ASTRO_PROJECT_PROVIDER", "openrouter")
    project = {"project": "romaneios", "model": "qwen2.5-coder:7b"}
    assert projects.task_provider(project) == "openrouter"
    assert projects.effective_model(project) is None
