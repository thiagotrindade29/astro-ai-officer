"""S6-26: duplicate a task, e.g. to run it again with another model."""

import importlib
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.memory import storage
from app.providers import health

NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def routes(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    return importlib.import_module("app.api.routes")


@pytest.fixture
def client(routes):
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def fake_health(installed=("qwen2.5-coder:7b", "qwen2.5-coder:3b"), provider="ollama"):
    def check(force=False, model=None):
        if provider != "ollama":
            return {"provider": provider, "status": "not_checked", "model": None,
                    "models": [], "message": ""}
        return health._status(model or "qwen2.5-coder:7b", sorted(installed))
    return check


def test_duplicate_completed_task_keeps_text_and_model(client):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW,
                                   model="qwen2.5-coder:3b")
    storage.update_task_status(original, "completed", NOW)
    with patch("app.core.orchestrator.logger.warning") as warning:
        response = client.post(f"/tasks/{original}/duplicate")
    assert response.status_code == 200
    copy = response.json()
    assert copy["id"] != original
    assert (copy["title"], copy["description"], copy["status"]) == (
        "Funcao maior", "Maior da lista", "pending")
    assert copy["model"] == "qwen2.5-coder:3b"
    assert copy["duplicated_from"] == original
    assert storage.get_task(original)["status"] == "completed"
    warning.assert_any_call("task_duplicated task_id=%s new_task_id=%s model=%s",
                            original, copy["id"], "qwen2.5-coder:3b")


def test_duplicate_with_another_model_or_the_default(client, routes):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW,
                                   model="qwen2.5-coder:3b")
    with patch.object(routes, "check_ai_provider", side_effect=fake_health()):
        other = client.post(f"/tasks/{original}/duplicate",
                            json={"model": "qwen2.5-coder:7b"}).json()
        default = client.post(f"/tasks/{original}/duplicate", json={"model": ""}).json()
        missing = client.post(f"/tasks/{original}/duplicate", json={"model": "llama3:70b"})
    assert other["model"] == "qwen2.5-coder:7b"
    assert default["model"] is None
    assert missing.status_code == 422
    assert missing.json()["detail"]["code"] == "model_not_installed"
    assert len(storage.get_tasks()) == 3


def test_duplicate_validates_provider_and_missing_task(client, routes):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW)
    with patch.object(routes, "check_ai_provider", side_effect=fake_health(provider="mock")):
        unsupported = client.post(f"/tasks/{original}/duplicate",
                                  json={"model": "qwen2.5-coder:3b"})
        plain = client.post(f"/tasks/{original}/duplicate", json={})
    assert unsupported.status_code == 422
    assert unsupported.json()["detail"]["code"] == "task_model_unsupported"
    assert plain.status_code == 200
    assert plain.json()["model"] is None
    assert client.post("/tasks/999999/duplicate").status_code == 404


def test_duplicate_of_a_running_task_is_allowed(client):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW)
    storage.update_task_status(original, "in_progress", NOW)
    response = client.post(f"/tasks/{original}/duplicate")
    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    assert storage.get_task(original)["status"] == "in_progress"


# --- S6-28: duplicate and orchestrate --------------------------------------

def test_duplicate_and_orchestrate_queues_the_copy(client, routes):
    from app.core.orchestrator import _leave_queue

    original = storage.create_task("Funcao maior", "Maior da lista", NOW,
                                   model="qwen2.5-coder:3b")
    storage.update_task_status(original, "completed", NOW)
    with patch.object(routes, "check_ai_provider", side_effect=fake_health()) as check, \
         patch.object(routes, "run_queued_orchestration") as run:
        response = client.post(f"/tasks/{original}/duplicate?orchestrate=true",
                               json={"model": "qwen2.5-coder:7b"})
    try:
        assert response.status_code == 202
        body = response.json()
        assert (body["orchestration"], body["queue_position"]) == ("queued", 1)
        assert (body["model"], body["duplicated_from"]) == ("qwen2.5-coder:7b", original)
        run.assert_called_once_with(body["id"])
        assert storage.get_task(body["id"])["queued_at"] is not None
        assert check.call_args.kwargs["model"] == "qwen2.5-coder:7b"
    finally:
        _leave_queue(response.json()["id"])


def test_duplicate_and_orchestrate_checks_the_inherited_model_first(client, routes):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW,
                                   model="qwen2.5-coder:3b")
    with patch.object(routes, "check_ai_provider",
                      side_effect=fake_health(installed=("qwen2.5-coder:7b",))), \
         patch.object(routes, "run_queued_orchestration") as run:
        response = client.post(f"/tasks/{original}/duplicate?orchestrate=true")
        missing = client.post("/tasks/999999/duplicate?orchestrate=true")
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert (detail["code"], detail["status"]) == ("ai_provider_unavailable", "model_missing")
    assert missing.status_code == 404
    run.assert_not_called()
    assert len(storage.get_tasks()) == 1


def test_duplicate_without_orchestrate_does_not_queue(client, routes):
    original = storage.create_task("Funcao maior", "Maior da lista", NOW)
    with patch.object(routes, "run_queued_orchestration") as run:
        response = client.post(f"/tasks/{original}/duplicate?orchestrate=false")
    assert response.status_code == 200
    assert "orchestration" not in response.json()
    run.assert_not_called()
