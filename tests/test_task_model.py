"""S6-25: each task may choose its own Ollama model."""

import importlib
import io
import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.memory import storage
from app.providers import health

NOW = datetime.now(timezone.utc).isoformat()
OLLAMA_ENV = {"AI_PROVIDER": "ollama", "OLLAMA_URL": "http://ollama.test:11434",
              "OLLAMA_MODEL": "qwen2.5-coder:7b"}


def tags(*names):
    return io.BytesIO(json.dumps({"models": [{"name": n} for n in names]}).encode("utf-8"))


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    health.clear_cache()
    yield
    health.clear_cache()


@pytest.fixture
def routes(db):
    return importlib.import_module("app.api.routes")


@pytest.fixture
def client(routes):
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def fake_health(installed=("qwen2.5-coder:7b", "qwen2.5-coder:3b"), provider="ollama"):
    """check_ai_provider double: answers for the asked model."""
    def check(force=False, model=None):
        if provider != "ollama":
            return {"provider": provider, "status": "not_checked", "model": None,
                    "models": [], "message": ""}
        return health._status(model or "qwen2.5-coder:7b",
                              None if installed is None else sorted(installed))
    return check


# --- health ---------------------------------------------------------------

def test_health_lists_installed_models_and_checks_the_asked_model(db):
    with patch.dict("os.environ", OLLAMA_ENV), \
         patch.object(health, "urlopen", return_value=tags("qwen2.5-coder:7b", "llama3:latest")):
        default = health.check_ai_provider()
        other = health.check_ai_provider(model="qwen2.5-coder:3b")
        latest = health.check_ai_provider(model="llama3")
    assert default["status"] == "ready"
    assert default["models"] == ["llama3:latest", "qwen2.5-coder:7b"]
    assert (other["model"], other["status"]) == ("qwen2.5-coder:3b", "model_missing")
    assert "ollama pull qwen2.5-coder:3b" in other["message"]
    assert latest["status"] == "ready"


def test_health_route_accepts_model(client, routes):
    with patch.object(routes, "check_ai_provider", side_effect=fake_health()) as check:
        body = client.get("/health/ai", params={"model": " qwen2.5-coder:3b "}).json()
    assert body["model"] == "qwen2.5-coder:3b"
    assert check.call_args.kwargs["model"] == "qwen2.5-coder:3b"


# --- create / edit --------------------------------------------------------

def test_create_task_with_model(client, routes):
    with patch.dict("os.environ", OLLAMA_ENV), \
         patch.object(routes, "check_ai_provider", side_effect=fake_health()):
        response = client.post("/tasks", json={"title": "Soma", "description": "Somar",
                                               "model": " qwen2.5-coder:3b "})
        plain = client.post("/tasks", json={"title": "Soma", "description": "Somar",
                                            "model": "  "})
    assert response.status_code == 200
    assert response.json()["model"] == "qwen2.5-coder:3b"
    assert storage.get_task(response.json()["id"])["model"] == "qwen2.5-coder:3b"
    assert storage.get_task(plain.json()["id"])["model"] is None


def test_create_rejects_missing_model_and_other_providers(client, routes):
    with patch.object(routes, "check_ai_provider", side_effect=fake_health()):
        missing = client.post("/tasks", json={"title": "Soma", "description": "Somar",
                                              "model": "llama3:70b"})
    assert missing.status_code == 422
    detail = missing.json()["detail"]
    assert detail["code"] == "model_not_installed"
    assert "ollama pull llama3:70b" in detail["message"]
    assert "qwen2.5-coder:3b" in detail["models"]

    with patch.object(routes, "check_ai_provider", side_effect=fake_health(provider="mock")):
        other = client.post("/tasks", json={"title": "Soma", "description": "Somar",
                                            "model": "qwen2.5-coder:3b"})
        plain = client.post("/tasks", json={"title": "Soma", "description": "Somar"})
    assert other.status_code == 422
    assert other.json()["detail"]["code"] == "task_model_unsupported"
    assert plain.status_code == 200
    assert len(storage.get_tasks()) == 1


def test_create_accepts_model_while_ollama_is_offline(client, routes):
    with patch.object(routes, "check_ai_provider", side_effect=fake_health(installed=None)):
        response = client.post("/tasks", json={"title": "Soma", "description": "Somar",
                                               "model": "qwen2.5-coder:3b"})
    assert response.status_code == 200


def test_edit_changes_and_clears_model(client, routes):
    task_id = storage.create_task("Soma", "Somar", NOW, model="qwen2.5-coder:3b")
    with patch.object(routes, "check_ai_provider", side_effect=fake_health()):
        title_only = client.patch(f"/tasks/{task_id}", json={"title": "Soma 2"})
        assert title_only.json()["model"] == "qwen2.5-coder:3b"
        changed = client.patch(f"/tasks/{task_id}", json={"model": "qwen2.5-coder:7b"})
        assert changed.json()["model"] == "qwen2.5-coder:7b"
        missing = client.patch(f"/tasks/{task_id}", json={"model": "llama3:70b"})
        assert missing.status_code == 422
        cleared = client.patch(f"/tasks/{task_id}", json={"model": ""})
        assert cleared.status_code == 200
        assert cleared.json()["model"] is None
        assert client.patch(f"/tasks/{task_id}", json={}).status_code == 422
    assert storage.get_task(task_id)["title"] == "Soma 2"


# --- orchestration --------------------------------------------------------

def test_orchestrate_checks_the_task_model(client, routes):
    task_id = storage.create_task("Soma", "Somar", NOW, model="qwen2.5-coder:3b")
    with patch.object(routes, "check_ai_provider",
                      side_effect=fake_health(installed=("qwen2.5-coder:7b",))):
        response = client.post(f"/tasks/{task_id}/orchestrate?background=true")
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert (detail["code"], detail["status"]) == ("ai_provider_unavailable", "model_missing")
    assert "qwen2.5-coder:3b" in detail["message"]
    assert storage.get_task(task_id)["status"] == "pending"


def test_every_agent_of_the_task_runs_with_its_model(db):
    from app.core import orchestrator

    task_id = storage.create_task("Implement the backend API", "Soma", NOW,
                                  model="qwen2.5-coder:3b")
    seen = []

    def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
        seen.append((agent_id, model))
        return {"agent_id": agent_id, "agent_name": agent_id, "provider": "ollama",
                "model": model, "status": "completed", "response": f"out {agent_id}"}

    with patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
         patch.object(orchestrator, "run_agent", side_effect=agent), \
         patch.object(orchestrator, "_save_and_test_code", return_value=None):
        result = orchestrator.orchestrate_task(task_id)
    assert result["status"] == "completed"
    assert seen and all(model == "qwen2.5-coder:3b" for _, model in seen)


def test_queue_wait_checks_the_task_model(db):
    from app.core import orchestrator

    task_id = storage.create_task("Soma", "Somar", NOW, model="qwen2.5-coder:3b")
    asked = []

    def check(force=False, model=None):
        asked.append(model)
        return {"provider": "ollama", "status": "ready", "model": model, "message": ""}

    with patch.object(orchestrator, "check_ai_provider", side_effect=check):
        orchestrator._wait_for_ai(task_id)
    assert asked == ["qwen2.5-coder:3b"]


def test_runner_uses_and_records_the_task_model(db):
    from app.agents import runner

    task_id = storage.create_task("Soma", "Somar", NOW)
    calls = []

    def provider(**kwargs):
        calls.append(kwargs["model"])
        return "ok"

    with patch.dict("os.environ", OLLAMA_ENV), \
         patch.object(runner, "get_provider", return_value=provider):
        runner.run_agent("software_engineer", "Implementar soma", task_id=task_id,
                         model="qwen2.5-coder:3b")
        runner.run_agent("software_engineer", "Implementar soma", task_id=task_id)
    assert calls == ["qwen2.5-coder:3b", "qwen2.5-coder:7b"]
    models = sorted(e["model"] for e in storage.get_executions(task_id=task_id))
    assert models == ["qwen2.5-coder:3b", "qwen2.5-coder:7b"]


def test_task_model_column_is_migrated(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        connection.execute("INSERT INTO tasks (title, description, status, created_at, "
                           "updated_at) VALUES ('a', 'b', 'pending', 'x', 'x')")
    monkeypatch.setattr(storage, "DB_PATH", path)
    storage.initialize_database()
    assert storage.get_task(1)["model"] is None
