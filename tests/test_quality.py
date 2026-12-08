from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.core.quality import get_quality
from app.memory import storage

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()


def _run(created, engineer_results, status="completed", minutes=4, model=None):
    """One orchestration run: engineer executions with pytest results, then QA."""
    stamp = created.isoformat()
    task_id = storage.create_task("Funcao", "Implementar", stamp)
    order = ["software_engineer", "qa_engineer"]
    storage.save_task_plan(task_id, "obj", [{"agent_id": a} for a in order], order, "r", stamp)
    storage.claim_task_and_start_plan(task_id, stamp)
    plan_id = storage.get_task_plan(task_id)["plan_id"]
    with storage.get_connection() as connection:
        for result in engineer_results:
            connection.execute(
                "INSERT INTO agent_executions (task_id, agent_id, input, status, started_at, "
                "finished_at, plan_id, sandbox_status, model) VALUES (?, 'software_engineer', "
                "'x', 'completed', ?, ?, ?, ?, ?)", (task_id, stamp, stamp, plan_id, result, model))
        end = (created + timedelta(minutes=minutes)).isoformat()
        connection.execute(
            "INSERT INTO agent_executions (task_id, agent_id, input, status, started_at, "
            "finished_at, plan_id, model) VALUES (?, 'qa_engineer', 'x', 'completed', ?, ?, ?, ?)",
            (task_id, stamp, end, plan_id, model))
        connection.execute("UPDATE task_plan_revisions SET status = ?, created_at = ? "
                           "WHERE plan_id = ?", (status, stamp, plan_id))
        connection.commit()
    return task_id


def test_quality_counts_first_try_correction_and_duration(db):
    recent = NOW - timedelta(days=1)
    _run(recent, ["passed"], minutes=4)
    _run(recent, ["failed", "passed"], minutes=6)
    _run(recent, ["timeout", "failed"], status="failed")
    _run(recent, [], minutes=2)                      # no pytest (e.g. HTML task)
    _run(NOW - timedelta(days=40), ["passed"])       # outside the window

    quality = get_quality(days=30, now=NOW)
    assert (quality["runs"], quality["completed"], quality["failed"]) == (4, 3, 1)
    assert quality["success_rate"] == 0.75
    assert quality["pytest"] == {
        "runs": 3, "passed_first_try": 1, "passed_after_correction": 1, "not_passed": 1,
        "first_try_rate": 0.333, "final_pass_rate": 0.667,
    }
    assert quality["average_run_seconds"] == 240.0   # (4 + 6 + 2) / 3 minutes
    assert get_quality(days=60, now=NOW)["runs"] == 5


def test_quality_without_runs_has_no_rates(db):
    quality = get_quality(days=30, now=NOW)
    assert quality["runs"] == 0
    assert quality["success_rate"] is None
    assert quality["pytest"]["first_try_rate"] is None
    assert quality["average_run_seconds"] is None


def test_quality_route_validates_days(db):
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    response = client.get("/dashboard/quality")
    assert response.status_code == 200
    assert response.json()["days"] == 30
    assert client.get("/dashboard/quality?days=0").status_code == 422
    assert client.get("/dashboard/quality?days=366").status_code == 422


def test_quality_by_model(db):
    recent = NOW - timedelta(days=1)
    _run(recent, ["passed"], model="qwen2.5-coder:7b", minutes=4)
    _run(recent, ["failed", "passed"], model="qwen2.5-coder:7b", minutes=6)
    _run(recent, ["failed", "failed"], status="failed", model="qwen2.5-coder:3b")
    _run(recent, ["passed"])                                   # before S6-24: no model

    by_model = {item["model"]: item for item in get_quality(days=30, now=NOW)["by_model"]}
    assert list(by_model) == ["qwen2.5-coder:7b", "qwen2.5-coder:3b", None]
    seven = by_model["qwen2.5-coder:7b"]
    assert (seven["runs"], seven["success_rate"], seven["average_run_seconds"]) == (2, 1.0, 300.0)
    assert (seven["pytest"]["first_try_rate"], seven["pytest"]["final_pass_rate"]) == (0.5, 1.0)
    three = by_model["qwen2.5-coder:3b"]
    assert (three["runs"], three["failed"], three["pytest"]["not_passed"]) == (1, 1, 1)
    assert by_model[None]["runs"] == 1


def test_runner_records_provider_and_model(db, monkeypatch):
    from app.agents import runner

    monkeypatch.setenv("AI_PROVIDER", "mock")
    task_id = storage.create_task("Funcao", "Implementar", NOW.isoformat())
    runner.run_agent("software_engineer", "Implementar soma", task_id=task_id)
    execution = storage.get_executions(task_id=task_id)[0]
    assert (execution["provider"], execution["model"]) == ("mock", "mock-v1")
