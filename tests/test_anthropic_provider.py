"""S7-06: Claude (Anthropic API) as a provider, for project tasks or for all of them."""

from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx
import pytest

from app.agents.errors import (
    ConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)
from app.core import orchestrator, projects
from app.providers import anthropic_provider, factory


def _message(*blocks, stop_reason="end_turn"):
    content = [SimpleNamespace(type=kind, text=text) for kind, text in blocks]
    return SimpleNamespace(content=content, stop_reason=stop_reason)


class FakeClient:
    """Records the stream request and answers with a fixed message (or raises)."""

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.requests, self.options = answer, error, [], None
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def __call__(self, **options):
        self.options = options
        return self

    def _stream(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        answer = self.answer
        stream = mock.MagicMock()
        stream.__enter__.return_value.get_final_message.return_value = answer
        return stream


def _call(client, model="claude-opus-5-5", limits=None, env=None):
    environment = {"ANTHROPIC_API_KEY": "test-key", **(env or {})}
    with mock.patch.dict("os.environ", environment, clear=False), \
            mock.patch.object(anthropic_provider.anthropic, "Anthropic", client):
        return anthropic_provider.generate_response(
            agent_name="Engineer", instructions="regras", task="faça", agent_id="software_engineer",
            model=model, limits=limits)


def test_streams_the_request_and_returns_only_text(monkeypatch):
    for name in ("ANTHROPIC_MAX_TOKENS", "ANTHROPIC_EFFORT", "ANTHROPIC_FALLBACKS",
                 "ANTHROPIC_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    client = FakeClient(_message(("thinking", ""), ("text", "### FILE: a.py"), ("text", "\nfim")))
    assert _call(client) == "### FILE: a.py\nfim"
    request = client.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["system"] == "regras"
    assert request["messages"] == [{"role": "user", "content": "faça"}]
    assert request["max_tokens"] == 16000
    assert request["output_config"] == {"effort": "high"}
    assert (request["betas"], request["fallbacks"]) == ([anthropic_provider.FALLBACK_BETA], "default")
    assert "thinking" not in request and "temperature" not in request
    assert client.options == {"api_key": "test-key", "timeout": 600}


def test_limits_effort_and_fallbacks_from_the_environment():
    client = FakeClient(_message(("text", "ok")))
    _call(client, model="claude-haiku-5-5", limits={"max_tokens": 40000, "timeout": 3600},
          env={"ANTHROPIC_EFFORT": "medium", "ANTHROPIC_MAX_TOKENS": "8000"})
    request = client.requests[0]
    assert request["max_tokens"] == 40000  # the larger one wins
    assert request["output_config"] == {"effort": "medium"}
    assert "fallbacks" not in request and "betas" not in request  # Haiku: no server fallback
    assert client.options["timeout"] == 3600

    client = FakeClient(_message(("text", "ok")))
    _call(client, model="claude-sonnet-5-5", limits={"max_tokens": 4096},
          env={"ANTHROPIC_FALLBACKS": "false", "ANTHROPIC_EFFORT": "bogus",
               "ANTHROPIC_MAX_TOKENS": "16000"})
    assert client.requests[0]["max_tokens"] == 16000
    assert client.requests[0]["output_config"] == {"effort": "high"}
    assert "fallbacks" not in client.requests[0]


def test_missing_key_and_refusal(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigurationFailure) as missing:
        anthropic_provider.generate_response(
            agent_name="E", instructions="r", task="t", agent_id="a", model="claude-opus-5-5")
    assert missing.value.code == "PROVIDER_CREDENTIALS_MISSING"

    with pytest.raises(ProviderRequestFailure) as refused:
        _call(FakeClient(_message(("text", ""), stop_reason="refusal")))
    assert refused.value.code == "PROVIDER_REFUSAL"


@pytest.mark.parametrize("error, failure", [
    (anthropic.APITimeoutError(request=httpx.Request("POST", "https://x")), ProviderTimeoutFailure),
    (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")),
     ProviderUnavailableFailure),
    (anthropic.APIStatusError("bad", response=httpx.Response(
        400, request=httpx.Request("POST", "https://x")), body=None), ProviderRequestFailure),
])
def test_sdk_errors_become_provider_failures(error, failure):
    with pytest.raises(failure):
        _call(FakeClient(error=error))


def test_factory_runner_model_and_project_rules(monkeypatch):
    assert factory.get_provider("anthropic") is anthropic_provider.generate_response
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert anthropic_provider.default_model() == "claude-opus-5-5"
    monkeypatch.setenv("ANTHROPIC_MODEL", " claude-sonnet-5-5 ")
    assert anthropic_provider.default_model() == "claude-sonnet-5-5"

    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("ASTRO_PROJECT_PROVIDER", "Anthropic")
    monkeypatch.delenv("ASTRO_PROJECT_MODEL", raising=False)
    project = {"project": "romaneios", "model": "qwen2.5-coder:7b"}
    assert projects.task_provider(project) == "anthropic"
    assert projects.effective_model(project) is None  # the Ollama name is not sent to Claude
    assert projects.task_provider({"model": "x:3b"}) == "ollama"
    assert orchestrator._checks_and_corrects(project)


def test_runner_records_the_claude_model(tmp_path, monkeypatch):
    from app.agents import runner
    from app.memory import storage

    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    calls = []

    def provider(**kwargs):
        calls.append(kwargs)
        return "ok"

    with mock.patch.object(runner, "get_provider", return_value=provider):
        result = runner.run_agent("software_engineer", "Implementar soma", provider="anthropic")
    assert (result["provider"], result["model"]) == ("anthropic", "claude-sonnet-5-5")
    assert calls[0]["model"] == "claude-sonnet-5-5"
