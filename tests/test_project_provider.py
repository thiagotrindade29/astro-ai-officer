"""S7-05: project tasks on their own provider (e.g. OpenAI) while the others stay on Ollama."""

import importlib
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from app.core import projects
from app.memory import storage

NOW = datetime.now(timezone.utc).isoformat()
ENV = {"AI_PROVIDER": "ollama", "ASTRO_PROJECT_PROVIDER": "openai",
       "OLLAMA_CORRECTION_ENABLED": "true"}


def test_task_provider_and_model(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "ollama")
    project, standalone = {"project": "p", "model": "qwen2.5-coder:3b"}, {"model": "x:3b"}
    assert projects.task_provider(project) == "ollama"
    assert projects.provider_override(project) is None

    monkeypatch.setenv("ASTRO_PROJECT_PROVIDER", " OpenAI ")
    assert projects.task_provider(project) == "openai"
    assert projects.provider_override(project) == "openai"
    assert projects.task_provider(standalone) == "ollama"
    assert projects.provider_override(standalone) is None
    # An Ollama model name means nothing to OpenAI: OPENAI_MODEL or ASTRO_PROJECT_MODEL.
    assert projects.effective_model(project) is None
    monkeypatch.setenv("ASTRO_PROJECT_MODEL", "gpt-5.5-mini")
    assert projects.effective_model(project) == "gpt-5.5-mini"
    assert projects.effective_model(standalone) == "x:3b"

    monkeypatch.setenv("ASTRO_PROJECT_PROVIDER", "claude-local")  # unknown: ignored
    assert projects.task_provider(project) == "ollama"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    monkeypatch.setenv("ASTRO_PROJECTS_DIR", str(tmp_path / "projects"))
    (tmp_path / "projects" / "romaneios").mkdir(parents=True)
    (tmp_path / "projects" / "romaneios" / "services.py").write_text(
        "def status(d):\n    return 'NORMAL'\n", encoding="utf-8")
    return tmp_path


def test_runner_uses_the_provider_of_the_call(db):
    from app.agents import runner

    asked, calls = [], []

    def provider(**kwargs):
        calls.append(kwargs)
        return "ok"

    def factory(name=None):
        asked.append(name)
        return provider

    with mock.patch.dict("os.environ", {"AI_PROVIDER": "ollama", "OPENAI_MODEL": "gpt-x"}), \
            mock.patch.object(runner, "get_provider", side_effect=factory):
        result = runner.run_agent("software_engineer", "Implementar soma", provider="openai")
        local = runner.run_agent("software_engineer", "Implementar soma")
    assert asked == ["openai", "ollama"]
    assert (result["provider"], result["model"]) == ("openai", "gpt-x")
    assert (local["provider"], local["model"]) == ("ollama", "qwen2.5-coder:3b")
    ollama_rules = (Path(runner.INSTRUCTIONS_DIR) / "ollama" / "software_engineer.md").read_text(
        encoding="utf-8")
    assert calls[0]["instructions"] != ollama_rules and calls[1]["instructions"] == ollama_rules
    execution = storage.get_connection().execute(
        "SELECT provider, model FROM agent_executions WHERE id = ?",
        (result["execution_id"],)).fetchone()
    assert tuple(execution) == ("openai", "gpt-x")


def _answer(body):
    return f"### FILE: services.py\n```python\n{body}```\n"


def _orchestrate(task_id, sandbox_results):
    from app.core import orchestrator

    calls, answers = [], iter([_answer("def status(d):\n    return 'X'\n"),
                               _answer("def status(d):\n    return 'CRITICO'\n")])

    def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, **kwargs):
        calls.append((agent_id, kwargs, task))
        response = next(answers) if agent_id == "software_engineer" else \
            f"out {agent_id} (não executado)"
        return {"agent_id": agent_id, "agent_name": agent_id,
                "provider": kwargs.get("provider", "ollama"), "model": kwargs.get("model"),
                "status": "completed", "response": response}

    results = iter(sandbox_results)
    with mock.patch.dict("os.environ", ENV), \
            mock.patch.object(orchestrator, "run_agent", side_effect=agent), \
            mock.patch.object(orchestrator, "run_sandbox_project_tests",
                              side_effect=lambda *_: next(results)), \
            mock.patch.object(orchestrator, "_save_and_test_code", return_value=None):
        result = orchestrator.orchestrate_task(task_id)
    return result, calls


def test_project_task_runs_on_openai_with_pytest_correction(db):
    task_id = storage.create_task("Implement the backend API", "Status CRITICO em services.py",
                                  NOW, project="romaneios", model="qwen2.5-coder:3b")
    failed = {"status": "failed", "summary": "1 failed", "output": "E   assert 'X'"}
    passed = {"status": "passed", "summary": "1 passed", "output": ""}
    result, calls = _orchestrate(task_id, [failed, passed])

    assert result["status"] == "completed"
    assert all(kwargs["provider"] == "openai" and kwargs["model"] is None
               and kwargs["limits"] == projects.project_limits() for _, kwargs, _ in calls)
    engineer = [task for agent_id, _, task in calls if agent_id == "software_engineer"]
    assert len(engineer) == 2  # first answer + pytest correction on OpenAI
    assert "TASK TITLE:" in engineer[0]  # full (non-Ollama) input format
    assert "A suíte pytest do projeto falhou" in engineer[1]


def test_standalone_task_stays_on_the_global_provider(db):
    task_id = storage.create_task("Implement the backend API", "Soma", NOW)
    _result, calls = _orchestrate(task_id, [])
    assert calls and all("provider" not in kwargs and "limits" not in kwargs
                         for _, kwargs, _ in calls)
    assert all("TASK TITLE:" not in task for _, _, task in calls)  # Ollama format


def test_readiness_checks_use_the_project_provider(db):
    from app.core import orchestrator
    from app.providers import health

    routes = importlib.import_module("app.api.routes")
    project = storage.create_task("Prazo", "Status", NOW, project="romaneios")
    standalone = storage.create_task("Soma", "Somar", NOW)
    asked = []

    def check(force=False, model=None, **kwargs):
        asked.append(kwargs.get("provider"))
        return health.check_ai_provider(model=model, **kwargs) if kwargs else {
            "provider": "ollama", "status": "ready", "model": model, "message": ""}

    with mock.patch.dict("os.environ", ENV), \
            mock.patch.object(orchestrator, "check_ai_provider", side_effect=check), \
            mock.patch.object(routes, "check_ai_provider", side_effect=check), \
            mock.patch.object(health, "_installed_models", side_effect=AssertionError):
        orchestrator._wait_for_ai(project)
        routes._require_ai_ready(project)
        routes._require_ai_ready(standalone)
    assert asked == ["openai", "openai", None]
    assert health.check_ai_provider(provider="openai")["status"] == "not_checked"
