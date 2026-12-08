"""S6-29: the final code of a task."""

import importlib
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.memory import storage

NOW = datetime.now(timezone.utc).isoformat()
FIRST = "Versao 1:\n```python\ndef maior(lista):\n    return lista[0]\n```\n"
FIXED = "Corrigido:\n```python\ndef maior(lista):\n    return max(lista)\n```\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    routes = importlib.import_module("app.api.routes")
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def engineer(task_id, output, plan_id=None, status="completed", sandbox=None, model=None):
    execution_id = storage.create_execution(
        task_id=task_id, agent_id="software_engineer", input_data="x", started_at=NOW,
        plan_id=plan_id, provider="ollama", model=model)
    storage.finish_execution(execution_id=execution_id, status=status,
                             output=output if status == "completed" else None,
                             error=None if status == "completed" else "boom",
                             finished_at=NOW)
    if sandbox:
        with storage.get_connection() as connection:
            connection.execute("UPDATE agent_executions SET sandbox_status = ?, "
                               "sandbox_summary = ? WHERE id = ?", (*sandbox, execution_id))
            connection.commit()
    return execution_id


def test_final_code_is_the_latest_engineer_block(client):
    task_id = storage.create_task("Maior", "Maior da lista", NOW)
    engineer(task_id, FIRST, sandbox=("failed", "1 failed"), model="qwen2.5-coder:3b")
    fixed = engineer(task_id, FIXED, sandbox=("passed", "3 passed"), model="qwen2.5-coder:3b")
    engineer(task_id, None, status="failed")
    body = client.get(f"/tasks/{task_id}/code").json()
    assert body["code"] == "def maior(lista):\n    return max(lista)\n"
    assert (body["language"], body["extension"], body["filename"]) == (
        "python", ".py", f"task_{task_id}.py")
    assert (body["execution_id"], body["model"]) == (fixed, "qwen2.5-coder:3b")
    assert body["pytest"] == {"status": "passed", "summary": "3 passed"}


def test_no_code_block_and_no_executions(client):
    empty = storage.create_task("Vazia", "Sem execucoes", NOW)
    prose = storage.create_task("Texto", "So texto", NOW)
    engineer(prose, "Nao consegui gerar codigo.")
    assert client.get(f"/tasks/{empty}/code").json()["code"] is None
    body = client.get(f"/tasks/{prose}/code").json()
    assert body["code"] is None and body["filename"] is None
    assert body["execution_id"] is not None
    assert client.get("/tasks/999999/code").status_code == 404


def test_unlabelled_block_is_a_text_file(client):
    task_id = storage.create_task("Sem linguagem", "Bloco sem rotulo", NOW)
    engineer(task_id, "```\nsome text\n```")
    body = client.get(f"/tasks/{task_id}/code").json()
    assert (body["code"], body["extension"], body["language"]) == ("some text\n", ".txt", None)
    assert body["filename"] == f"task_{task_id}.txt"
    assert body["pytest"] is None
