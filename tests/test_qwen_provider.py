"""S7-07: Qwen (Alibaba Cloud Model Studio) as a provider, with a monthly spend ceiling."""

import json
from types import SimpleNamespace
from unittest import mock

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from app.agents.errors import ConfigurationFailure, ProviderRequestFailure
from app.core import ai_budget, projects
from app.memory import storage
from app.providers import factory, qwen_provider


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    for name in ("ASTRO_AI_BUDGET_USD", "QWEN_PRICE_INPUT", "QWEN_PRICE_OUTPUT",
                 "QWEN_MAX_TOKENS", "QWEN_TIMEOUT", "QWEN_THINKING", "QWEN_BASE_URL",
                 "QWEN_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QWEN_API_KEY", "test-key")
    return tmp_path


def _response(text="ok", prompt=1000, completion=500):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion))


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


def _call(client, model="qwen3.7-plus", limits=None):
    with mock.patch.object(qwen_provider, "OpenAI", client):
        return qwen_provider.generate_response(
            agent_name="E", instructions="regras", task="faça", agent_id="software_engineer",
            model=model, limits=limits)


def test_calls_the_compatible_api_and_counts_the_spend(usage_dir):
    client = FakeOpenAI(_response("### FILE: a.py", prompt=100_000, completion=20_000))
    assert _call(client, limits={"max_tokens": 4096, "timeout": 3600}) == "### FILE: a.py"
    request = client.requests[0]
    assert request["model"] == "qwen3.7-plus"
    assert request["messages"] == [{"role": "system", "content": "regras"},
                                   {"role": "user", "content": "faça"}]
    assert request["max_tokens"] == 8192 and "extra_body" not in request
    assert client.options == {"api_key": "test-key", "timeout": 3600,
                              "base_url": qwen_provider.DEFAULT_BASE_URL}

    state = ai_budget.summary()
    # 100k input at $0.40/M + 20k output at $1.60/M
    assert state["spent_usd"] == pytest.approx(0.04 + 0.032)
    assert (state["calls"], state["input_tokens"], state["output_tokens"]) == (1, 100_000, 20_000)
    assert state["models"]["qwen/qwen3.7-plus"]["calls"] == 1
    saved = json.loads((usage_dir / "ai_usage.json").read_text(encoding="utf-8"))
    assert list(saved) == [state["month"]]


def test_thinking_and_prices_from_the_environment(usage_dir, monkeypatch):
    monkeypatch.setenv("QWEN_THINKING", "false")
    monkeypatch.setenv("QWEN_PRICE_INPUT", "1")
    monkeypatch.setenv("QWEN_PRICE_OUTPUT", "2")
    client = FakeOpenAI(_response(prompt=1_000_000, completion=1_000_000))
    _call(client, model="qwen-plus-2025-12-01")
    assert client.requests[0]["extra_body"] == {"enable_thinking": False}
    assert ai_budget.summary()["spent_usd"] == pytest.approx(3.0)
    monkeypatch.delenv("QWEN_PRICE_INPUT")
    monkeypatch.delenv("QWEN_PRICE_OUTPUT")
    assert ai_budget.price("qwen-plus-2025-12-01") == (0.40, 1.20)
    assert ai_budget.price("modelo-novo") == ai_budget.UNKNOWN_PRICE


def test_budget_warns_then_blocks_before_spending(usage_dir, monkeypatch, caplog):
    monkeypatch.setenv("ASTRO_AI_BUDGET_USD", "0.1")
    client = FakeOpenAI(_response(prompt=100_000, completion=30_000))  # $0.088 = 88%
    with caplog.at_level("WARNING"):
        _call(client)
    assert "ai_budget_warning" in caplog.text
    assert ai_budget.summary()["percent"] == pytest.approx(88.0)

    _call(client)  # 88% < 100%: allowed, now over the ceiling
    with pytest.raises(ConfigurationFailure) as blocked:
        _call(client)
    assert blocked.value.code == "PROVIDER_BUDGET_EXCEEDED"
    assert len(client.requests) == 2  # the blocked call never reached the API


def test_missing_key_and_denied_model(usage_dir, monkeypatch):
    monkeypatch.delenv("QWEN_API_KEY")
    with pytest.raises(ConfigurationFailure) as missing:
        _call(FakeOpenAI(_response()))
    assert missing.value.code == "PROVIDER_CREDENTIALS_MISSING"

    monkeypatch.setenv("QWEN_API_KEY", "test-key")
    denied = openai.PermissionDeniedError(
        "Access to model denied.", response=httpx.Response(
            403, request=httpx.Request("POST", "https://x")), body=None)
    with pytest.raises(ProviderRequestFailure):
        _call(FakeOpenAI(error=denied))
    assert ai_budget.summary()["calls"] == 0


def test_wiring_and_usage_endpoint(usage_dir, monkeypatch):
    assert factory.get_provider("qwen") is qwen_provider.generate_response
    assert qwen_provider.default_model() == "qwen3.7-plus"
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("ASTRO_PROJECT_PROVIDER", "qwen")
    project = {"project": "romaneios", "model": "qwen2.5-coder:7b"}
    assert projects.task_provider(project) == "qwen"
    assert projects.effective_model(project) is None

    from app.main import app
    monkeypatch.setenv("ASTRO_AI_BUDGET_USD", "1")
    ai_budget.record("qwen", "qwen3.7-plus", 1_000_000, 0)
    body = TestClient(app).get("/ai/usage").json()
    assert (body["spent_usd"], body["budget_usd"], body["percent"]) == (0.4, 1.0, 40.0)
