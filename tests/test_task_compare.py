"""S6-27: compare a task with its original and copies."""

import importlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.memory import storage

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    routes = importlib.import_module("app.api.routes")
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def add_run(task_id, status, model, pytest_statuses, seconds):
    """One plan revision with engineer executions (pytest statuses) and a QA."""
    with storage.get_connection() as connection:
        revision = connection.execute(
            "SELECT COALESCE(MAX(revision_number), 0) + 1 FROM task_plan_revisions "
            "WHERE task_id = ?", (task_id,)).fetchone()[0]
        plan_id = connection.execute("""
            INSERT INTO task_plan_revisions (task_id, revision_number, objective,
                selected_agents, execution_order, reasoning_summary, status, created_at,
                updated_at) VALUES (?, ?, 'o', ?, ?, 'r', ?, ?, ?)""",
            (task_id, revision, json.dumps(["software_engineer"]),
             json.dumps(["software_engineer"]), status, at(0), at(seconds))).lastrowid
        connection.commit()
    agents = [("software_engineer", s) for s in pytest_statuses] + [("qa_engineer", None)]
    for index, (agent, sandbox) in enumerate(agents):
        execution_id = storage.create_execution(
            task_id=task_id, agent_id=agent, input_data="x", started_at=at(index),
            plan_id=plan_id, provider="ollama", model=model)
        storage.finish_execution(execution_id=execution_id, status="completed",
                                 output="ok", error=None,
                                 finished_at=at(seconds if agent == "qa_engineer" else index))
        if sandbox:
            with storage.get_connection() as connection:
                connection.execute("UPDATE agent_executions SET sandbox_status = ? "
                                   "WHERE id = ?", (sandbox, execution_id))
                connection.commit()
    return plan_id


def test_family_from_any_member(client):
    original = storage.create_task("Maior", "Maior da lista", at(0), model="qwen2.5-coder:3b")
    copy = storage.create_task("Maior", "Maior da lista", at(1), model="qwen2.5-coder:7b",
                               duplicated_from=original)
    copy_of_copy = storage.create_task("Maior", "Maior da lista", at(2),
                                       duplicated_from=copy)
    storage.create_task("Outra", "Nada a ver", at(3))
    add_run(original, "completed", "qwen2.5-coder:3b", ["failed", "passed"], 191.8)
    add_run(copy, "failed", "qwen2.5-coder:7b", ["failed"], 50)
    add_run(copy, "completed", "qwen2.5-coder:7b", ["passed"], 182)

    for member in (original, copy, copy_of_copy):
        body = client.get(f"/tasks/{member}/compare").json()
        assert body["task_id"] == member
        assert body["root_id"] == original
        assert [t["id"] for t in body["tasks"]] == [original, copy, copy_of_copy]

    tasks = client.get(f"/tasks/{copy}/compare").json()["tasks"]
    first, second, third = tasks
    assert first["last_run"] == {"plan_id": first["last_run"]["plan_id"],
                                 "status": "completed", "model": "qwen2.5-coder:3b",
                                 "pytest_first": "failed", "pytest_final": "passed",
                                 "seconds": 191.8}
    assert first["runs"] == 1 and first["duplicated_from"] is None
    assert second["runs"] == 2
    assert (second["last_run"]["pytest_first"], second["last_run"]["seconds"]) == ("passed", 182)
    assert (third["runs"], third["last_run"], third["model"]) == (0, None, None)
    assert third["duplicated_from"] == copy


def test_task_without_copies_and_missing_task(client):
    alone = storage.create_task("Sozinha", "Sem copias", at(0))
    body = client.get(f"/tasks/{alone}/compare").json()
    assert [t["id"] for t in body["tasks"]] == [alone]
    assert client.get("/tasks/999999/compare").status_code == 404


def test_running_task_has_no_time_yet(client):
    task_id = storage.create_task("Rodando", "Em andamento", at(0))
    add_run(task_id, "executing", "qwen2.5-coder:7b", ["failed"], 30)
    run = client.get(f"/tasks/{task_id}/compare").json()["tasks"][0]["last_run"]
    assert (run["status"], run["seconds"]) == ("executing", None)
