"""S7-04: model, context and answer limits for project tasks."""

import io
import json
from datetime import datetime, timezone
from unittest import mock

import pytest

from app.core import projects
from app.memory import storage

NOW = datetime.now(timezone.utc).isoformat()


def test_project_limits_defaults_env_and_invalid(monkeypatch):
    assert projects.project_limits() == {"num_ctx": 32768, "max_tokens": 4096, "timeout": 3600}
    monkeypatch.setenv("ASTRO_PROJECT_NUM_CTX", "16384")
    monkeypatch.setenv("ASTRO_PROJECT_MAX_TOKENS", "abc")
    assert projects.project_limits() == {"num_ctx": 16384, "max_tokens": 4096, "timeout": 3600}
    monkeypatch.setenv("ASTRO_PROJECT_MAX_TOKENS", "-5")
    assert projects.project_limits()["max_tokens"] == 4096


def test_context_budget_follows_the_model_context(monkeypatch):
    # (32768 - 4096 - 2000) tokens * 3 chars: a ~1.300-line project fits.
    assert projects._context_budget() == 80016
    monkeypatch.setenv("ASTRO_PROJECT_NUM_CTX", "8192")
    monkeypatch.setenv("ASTRO_PROJECT_MAX_TOKENS", "4096")
    assert projects._context_budget() == 6288
    monkeypatch.setenv("ASTRO_PROJECT_NUM_CTX", "4096")
    assert projects._context_budget() == 4000  # floor
    monkeypatch.setenv("ASTRO_PROJECT_CONTEXT_CHARS", "50000")
    assert projects._context_budget() == 50000  # explicit wins


def test_effective_model(monkeypatch):
    assert projects.effective_model({"project": "p"}) is None
    monkeypatch.setenv("ASTRO_PROJECT_MODEL", " qwen2.5-coder:14b ")
    assert projects.effective_model({"project": "p"}) == "qwen2.5-coder:14b"
    assert projects.effective_model({"project": "p", "model": "x:7b"}) == "x:7b"
    assert projects.effective_model({"project": None}) is None
    assert projects.effective_model(None) is None


def _ollama_answer():
    return io.BytesIO(json.dumps({"message": {"content": "ok"}, "done_reason": "stop"})
                      .encode("utf-8"))


def test_ollama_uses_the_call_limits(monkeypatch):
    from app.providers import ollama_provider

    sent = []

    def fake_urlopen(request, timeout):
        sent.append({**json.loads(request.data.decode("utf-8"))["options"], "timeout": timeout})
        return _ollama_answer()

    monkeypatch.setattr(ollama_provider, "urlopen", fake_urlopen)
    ollama_provider.generate_response("E", "i", "t", "software_engineer", "m")
    ollama_provider.generate_response("E", "i", "t", "software_engineer", "m",
                                      limits={"num_ctx": 32768, "max_tokens": 4096,
                                              "timeout": 3600})
    assert sent == [{"num_predict": 1200, "num_ctx": 8192, "timeout": 600.0},
                    {"num_predict": 4096, "num_ctx": 32768, "timeout": 3600.0}]


def test_openai_uses_the_call_limits(monkeypatch):
    from app.providers import openai_provider

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = mock.MagicMock()
    client.responses.create.return_value.output_text = "ok"
    with mock.patch.object(openai_provider, "OpenAI", return_value=client):
        openai_provider.generate_response("E", "i", "t", "software_engineer", "gpt")
        openai_provider.generate_response("E", "i", "t", "software_engineer", "gpt",
                                          limits={"max_tokens": 4096})
        monkeypatch.setenv("OPENAI_MAX_TOKENS", "2000")
        openai_provider.generate_response("E", "i", "t", "software_engineer", "gpt")
    sizes = [call.kwargs["max_output_tokens"] for call in client.responses.create.call_args_list]
    assert sizes == [1000, 4096, 2000]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    monkeypatch.setenv("ASTRO_PROJECTS_DIR", str(tmp_path / "projects"))
    (tmp_path / "projects" / "romaneios").mkdir(parents=True)
    (tmp_path / "projects" / "romaneios" / "services.py").write_text("x = 1\n", encoding="utf-8")


def test_runner_passes_limits_only_when_given(db):
    from app.agents import runner

    calls = []

    def provider(**kwargs):
        calls.append(kwargs)
        return "ok"

    with mock.patch.dict("os.environ", {"AI_PROVIDER": "ollama"}), \
            mock.patch.object(runner, "get_provider", return_value=provider):
        runner.run_agent("software_engineer", "Implementar soma")
        runner.run_agent("software_engineer", "Implementar soma",
                         limits={"num_ctx": 1, "max_tokens": 2})
    assert "limits" not in calls[0]
    assert calls[1]["limits"] == {"num_ctx": 1, "max_tokens": 2}


def _run(task_id):
    from app.core import orchestrator

    seen = []

    def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None,
              limits=None):
        seen.append((agent_id, model, limits))
        return {"agent_id": agent_id, "agent_name": agent_id, "provider": "ollama",
                "model": model, "status": "completed", "response": f"out {agent_id}"}

    with mock.patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
            mock.patch.object(orchestrator, "run_agent", side_effect=agent), \
            mock.patch.object(orchestrator, "_save_and_test_code", return_value=None):
        orchestrator.orchestrate_task(task_id)
    return seen


def test_project_task_agents_get_project_model_and_limits(db, monkeypatch):
    monkeypatch.setenv("ASTRO_PROJECT_MODEL", "qwen2.5-coder:7b")
    project_task = storage.create_task("Implement the backend API", "Status", NOW,
                                       project="romaneios")
    seen = _run(project_task)
    assert seen and all(model == "qwen2.5-coder:7b" for _, model, _ in seen)
    assert all(limits == projects.project_limits() for _, _, limits in seen)

    own = storage.create_task("Implement the backend API", "Status", NOW,
                              project="romaneios", model="qwen2.5-coder:3b")
    assert all(model == "qwen2.5-coder:3b" for _, model, _ in _run(own))

    standalone = storage.create_task("Implement the backend API", "Soma", NOW)
    assert all(model is None and limits is None for _, model, limits in _run(standalone))


def test_queue_and_orchestrate_check_the_project_model(db, monkeypatch):
    import importlib
    from app.core import orchestrator

    routes = importlib.import_module("app.api.routes")
    monkeypatch.setenv("ASTRO_PROJECT_MODEL", "qwen2.5-coder:7b")
    task_id = storage.create_task("Prazo", "Status", NOW, project="romaneios")
    asked = []

    def check(force=False, model=None):
        asked.append(model)
        return {"provider": "ollama", "status": "ready", "model": model, "message": ""}

    with mock.patch.object(orchestrator, "check_ai_provider", side_effect=check), \
            mock.patch.object(routes, "check_ai_provider", side_effect=check):
        orchestrator._wait_for_ai(task_id)
        routes._require_ai_ready(task_id)
    assert asked == ["qwen2.5-coder:7b", "qwen2.5-coder:7b"]
