import re
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.core.task_report import _fenced, build_task_report
from app.memory import storage

NOW = "2026-12-08T12:00:00+00:00"
LATER = "2026-12-08T12:01:05+00:00"
ENGINEER_OUTPUT = "Aqui está:\n```python\ndef soma(a, b):\n    return a + b\n```\nFim."


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def _finish(execution_id, output, status="completed"):
    with storage.get_connection() as connection:
        connection.execute(
            "UPDATE agent_executions SET status = ?, output = ?, finished_at = ? WHERE id = ?",
            (status, output, LATER, execution_id))
        connection.commit()


def _orchestrated_task():
    task_id = storage.create_task("Funcao soma", "Implementar soma(a, b)", NOW)
    order = ["software_engineer", "qa_engineer"]
    storage.save_task_plan(task_id, "Somar dois números", [{"agent_id": a} for a in order],
                           order, "Engenheiro escreve, QA revisa", NOW)
    storage.claim_task_and_start_plan(task_id, NOW)
    plan_id = storage.get_task_plan(task_id)["plan_id"]
    engineer = storage.create_execution(task_id, "software_engineer", "in", NOW, plan_id=plan_id)
    _finish(engineer, ENGINEER_OUTPUT)
    storage.save_execution_sandbox_result(engineer, "passed", "1 passed in 0.01s", ".\n1 passed")
    qa = storage.create_execution(task_id, "qa_engineer", "in", NOW, plan_id=plan_id)
    _finish(qa, "Parecer: ok.\n```\ntrecho citado\n```\n````extra````")
    storage.update_task_status(task_id, "completed", LATER)
    return task_id, engineer, qa


def test_report_download_has_every_section(client):
    task_id, engineer, qa = _orchestrated_task()
    response = client.get(f"/tasks/{task_id}/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["content-disposition"] == f'attachment; filename="task_{task_id}.md"'
    report = response.text
    assert report.startswith(f"# Tarefa #{task_id}: Funcao soma\n")
    assert "- **Status:** completed" in report
    assert "## Descrição\n\nImplementar soma(a, b)" in report
    assert "software_engineer → qa_engineer" in report
    assert "```python\ndef soma(a, b):\n    return a + b\n```" in report
    assert "Aqui está" not in report  # only the code block, not the chat around it
    assert "**passed**: 1 passed in 0.01s" in report
    assert f"| {engineer} | software_engineer | completed | {NOW} | 1m 05s | 1 passed in 0.01s | — |" in report
    assert f"| {qa} | qa_engineer | completed |" in report


def test_model_text_cannot_break_out_of_its_fence(client):
    task_id, _, _ = _orchestrated_task()
    report = build_task_report(task_id)
    qa_section = report.split("## Relatório do QA\n\n", 1)[1].split("\n\n## Execuções", 1)[0]
    assert qa_section.startswith("`````markdown\n")
    assert qa_section.endswith("\n`````")
    assert _fenced("a ``` b") == "````\na ``` b\n````"


def test_report_for_new_task_and_missing_task(client):
    task_id = storage.create_task("Nova", "Sem nada | ainda", NOW)
    report = client.get(f"/tasks/{task_id}/report").text
    assert "Sem plano ainda." in report
    assert "Nenhum código gerado." in report
    assert "Sem relatório do QA." in report
    assert "| — | — | — | — | — | — | — |" in report
    assert client.get("/tasks/999999/report").status_code == 404


def test_report_shows_human_review_and_failures(client):
    task_id = storage.create_task("Falhou", "x", NOW)
    engineer = storage.create_execution(task_id, "software_engineer", "in", NOW)
    with storage.get_connection() as connection:
        connection.execute("UPDATE agent_executions SET status = 'failed', failure_code = ?, "
                           "finished_at = ? WHERE id = ?", ("PROVIDER_TIMEOUT", LATER, engineer))
        connection.commit()
    storage.update_task_status(task_id, "failed", LATER)
    storage.cancel_task(task_id, "descartada | teste", LATER)
    report = build_task_report(task_id)
    assert "- **Revisão humana:** cancelled em" in report
    assert "“descartada | teste”" in report
    assert re.search(rf"\| {engineer} \| software_engineer \| failed \| .* \| PROVIDER_TIMEOUT \|", report)
