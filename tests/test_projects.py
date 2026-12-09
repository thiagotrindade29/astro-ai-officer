"""S7-01: a task works on an existing project (files in, changes out as a copy + diff)."""

import importlib
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import projects
from app.memory import storage

NOW = datetime.now(timezone.utc).isoformat()

SERVICES = "def status(dias):\n    return 'NORMAL'\n"
ANSWER = (
    "Mudanças:\n\n"
    "### FILE: services.py\n"
    "```python\n"
    "def status(dias):\n"
    "    return 'CRITICO' if dias > 2 else 'NORMAL'\n"
    "```\n\n"
    "### FILE: `tests/test_status.py`\n"
    "```python\n"
    "from services import status\n\n"
    "def test_critico():\n"
    "    assert status(3) == 'CRITICO'\n"
    "```\n"
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setenv("ASTRO_PROJECTS_DIR", str(root))
    folder = root / "romaneios"
    (folder / "tests").mkdir(parents=True)
    (folder / "app.py").write_text("import services\n", encoding="utf-8")
    (folder / "services.py").write_text(SERVICES, encoding="utf-8")
    (folder / "requirements.txt").write_text("pandas\n", encoding="utf-8")
    (folder / "tests" / "test_app.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (folder / ".venv").mkdir()
    (folder / ".venv" / "lib.py").write_text("x = 1\n", encoding="utf-8")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "app.py").write_text("x\n", encoding="utf-8")
    (folder / "dados.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    return folder


def test_list_projects_skips_tool_folders(project):
    assert projects.list_projects() == [{
        "name": "romaneios", "files": 4,
        "size": sum((project / name).stat().st_size for name in (
            "app.py", "services.py", "requirements.txt", "tests/test_app.py")),
        "has_requirements": True, "has_tests": True,
    }]


@pytest.mark.parametrize("name", ["../romaneios", "romaneios/..", ".venv", "", None, "nada"])
def test_project_path_rejects_bad_or_missing_names(project, name):
    assert projects.project_path(name) is None


def test_context_puts_mentioned_files_first_and_respects_budget(project, monkeypatch):
    context, included, omitted = projects.project_context("romaneios", "Ajustar services.py")
    assert included[0] == "services.py"
    assert included[1] == "requirements.txt"
    assert "### FILE: services.py\n```python\n" + SERVICES.rstrip() in context
    assert ".venv" not in context and "dados.xls" not in context and omitted == []

    monkeypatch.setenv("ASTRO_PROJECT_CONTEXT_CHARS", "1000")
    (project / "grande.py").write_text("# x\n" * 400, encoding="utf-8")
    context, included, omitted = projects.project_context("romaneios", "services")
    assert "grande.py" in omitted and "grande.py" not in included
    assert "Arquivos fora do contexto (limite): grande.py" in context


def test_parse_file_changes_keeps_safe_paths_only():
    response = ANSWER + (
        "### FILE: ../fora.py\n```python\nx = 1\n```\n"
        "### FILE: /etc/passwd\n```\nx\n```\n"
        "### FILE: C:\\win.py\n```\nx\n```\n"
        "### FILE: .git/config\n```\nx\n```\n"
        "## ARQUIVO: docs\\notas.md\n~~~md\n# usa ``` dentro\n~~~\n"
    )
    changes = projects.parse_file_changes(response)
    assert list(changes) == ["services.py", "tests/test_status.py", "docs/notas.md"]
    assert changes["docs/notas.md"] == "# usa ``` dentro\n"
    assert projects.parse_file_changes("```python\nx = 1\n```") == {}


def test_apply_changes_to_a_copy_with_diff(project, tmp_path):
    result = projects.apply_project_changes(7, "romaneios", ANSWER)
    copy = tmp_path / "workspace" / "task_7" / "project"
    assert result["dir"] == copy
    assert result["modified"] == ["services.py"]
    assert result["created"] == ["tests/test_status.py"]
    assert "CRITICO" in (copy / "services.py").read_text(encoding="utf-8")
    assert (copy / "tests" / "test_status.py").is_file()
    assert (copy / "app.py").is_file() and (copy / "dados.xls").is_file()
    assert not (copy / ".venv").exists() and not (copy / "__pycache__").exists()
    assert (project / "services.py").read_text(encoding="utf-8") == SERVICES  # untouched
    diff = result["diff"].read_text(encoding="utf-8")
    assert result["diff"].name == "project.diff"
    assert "--- a/services.py" in diff and "+    return 'CRITICO'" in diff
    assert "--- /dev/null" in diff and "+++ b/tests/test_status.py" in diff

    again = projects.apply_project_changes(7, "romaneios", ANSWER)
    assert again["dir"].name == "project_2" and again["diff"].name == "project_2.diff"
    assert projects.apply_project_changes(7, "romaneios", "sem arquivos") is None


# ---------------------------------------------------------------- API and orchestration

@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()


@pytest.fixture
def client(db):
    routes = importlib.import_module("app.api.routes")
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def test_create_list_edit_and_duplicate_project_tasks(client, project):
    assert [p["name"] for p in client.get("/projects").json()] == ["romaneios"]

    created = client.post("/tasks", json={"title": "Prazo critico", "description": "Status",
                                          "project": " romaneios "})
    assert created.status_code == 200 and created.json()["project"] == "romaneios"
    task_id = created.json()["id"]
    assert storage.get_task(task_id)["project"] == "romaneios"

    missing = client.post("/tasks", json={"title": "Outro", "description": "x y",
                                          "project": "nada"})
    assert missing.status_code == 422
    assert missing.json()["detail"]["code"] == "project_not_found"
    assert missing.json()["detail"]["projects"] == ["romaneios"]

    copy = client.post(f"/tasks/{task_id}/duplicate").json()
    assert copy["project"] == "romaneios"

    assert client.patch(f"/tasks/{task_id}", json={"project": "nada"}).status_code == 422
    cleared = client.patch(f"/tasks/{task_id}", json={"project": ""})
    assert cleared.status_code == 200 and cleared.json()["project"] is None
    assert client.patch(f"/tasks/{task_id}", json={"project": "romaneios"}).json()[
        "project"] == "romaneios"


def test_engineer_gets_the_project_and_its_answer_is_applied(db, project, tmp_path):
    from app.core import orchestrator

    task_id = storage.create_task("Implement the backend API",
                                  "Status CRITICO em services.py", NOW, project="romaneios")
    inputs = {}

    def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None,
              limits=None):
        inputs[agent_id] = task
        response = ANSWER if agent_id == "software_engineer" else f"out {agent_id}"
        return {"agent_id": agent_id, "agent_name": agent_id, "provider": "mock",
                "model": model, "status": "completed", "response": response}

    with patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
         patch.object(orchestrator, "run_agent", side_effect=agent):
        result = orchestrator.orchestrate_task(task_id)

    assert result["status"] == "completed"
    engineer = inputs["software_engineer"]
    assert "Projeto existente: romaneios" in engineer
    assert "### FILE: services.py" in engineer and "### FILE: caminho/relativo" in engineer
    assert all("Projeto existente" not in text
               for agent_id, text in inputs.items() if agent_id != "software_engineer")
    copy = tmp_path / "workspace" / "task_{}".format(task_id) / "project"
    assert "CRITICO" in (copy / "services.py").read_text(encoding="utf-8")
    assert not (tmp_path / "workspace" / f"task_{task_id}" / "engenheiro.py").exists()


def test_project_echo_is_not_flagged_and_correction_keeps_the_format(db, project):
    from app.core import orchestrator

    task = {"id": 1, "title": "Prazo", "description": "Status", "project": "romaneios"}
    prompt = orchestrator._correction_input(task, ANSWER, ["PYTHON_SYNTAX_ERROR"])
    assert "### FILE: caminho/relativo" in prompt and "único bloco" not in prompt.split(
        "Problemas encontrados")[1]
    plain = orchestrator._correction_input({**task, "project": None}, ANSWER, [])
    assert plain.endswith("dentro de um único bloco de código.")

    with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}):
        full = orchestrator._orchestration_input(task, "software_engineer", "x", [])
        bare = orchestrator._orchestration_input(task, "software_engineer", "x", [],
                                                 include_project=False)
    assert "### FILE: services.py" in full and "### FILE" not in bare
