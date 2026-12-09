"""S7-03: the sandbox runs the project's own pytest suite on the changed copy."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from app.core import sandbox_tests
from app.memory import storage

_RUNNER_PATH = Path(__file__).resolve().parents[1] / "sandbox" / "runner.py"
_spec = importlib.util.spec_from_file_location("sandbox_runner_projects", _RUNNER_PATH)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

NOW = datetime.now(timezone.utc).isoformat()
SERVICES_OK = "def status(dias):\n    return 'CRITICO' if dias > 2 else 'NORMAL'\n"
SERVICES_BAD = "def status(dias):\n    return 'NORMAL'\n"
SUITE = "from services import status\n\n\ndef test_critico():\n    assert status(3) == 'CRITICO'\n"


def _project(root, services=SERVICES_OK, tests=SUITE, requirements=None):
    (root / "tests").mkdir(parents=True)
    (root / "services.py").write_text(services, encoding="utf-8")
    if tests is not None:
        (root / "tests" / "test_services.py").write_text(tests, encoding="utf-8")
    if requirements is not None:
        (root / "requirements.txt").write_text(requirements, encoding="utf-8")
    return root


@pytest.fixture
def dirs(tmp_path):
    workspace, results = tmp_path / "workspace", tmp_path / "results"
    (workspace / "task_7").mkdir(parents=True)
    results.mkdir()
    return workspace, results


def _request(dirs, payload):
    workspace, results = dirs
    request = results / "task_7.request"
    request.write_text(json.dumps(payload), encoding="utf-8")
    result = runner.handle_request(request, workspace, results, project_timeout=60)
    assert not request.exists()
    return result


def test_runner_runs_the_project_suite_from_its_root(dirs):
    _project(dirs[0] / "task_7" / "project_2")
    result = _request(dirs, {"project": "project_2"})
    assert result["status"] == "passed" and "1 passed" in result["summary"]
    copy = dirs[0] / "task_7" / "project_2"
    assert not (copy / ".pytest_cache").exists()
    assert not (copy / "tests" / "__pycache__").exists()  # ran on a throwaway copy


def test_runner_reports_failing_and_missing_suites(dirs):
    _project(dirs[0] / "task_7" / "project", services=SERVICES_BAD)
    failed = _request(dirs, {"project": "project"})
    assert failed["status"] == "failed" and "1 failed" in failed["summary"]
    assert "AssertionError" in failed["output"] or "assert" in failed["output"]

    _project(dirs[0] / "task_7" / "project_3", tests=None)
    assert _request(dirs, {"project": "project_3"})["status"] == "no_tests"


def test_runner_reports_missing_dependencies_without_running(dirs):
    _project(dirs[0] / "task_7" / "project", requirements=(
        "# deps\npytest>=8\n-r outro.txt\n\npacote-que-nao-existe-astro==1.0  # x\n"
        "outro_inexistente_astro[extra]>=2\n"))
    result = _request(dirs, {"project": "project"})
    assert result["status"] == "error" and result["output"] == ""
    assert result["summary"].startswith(
        "dependências faltando no sandbox: pacote-que-nao-existe-astro, outro_inexistente_astro")
    assert "sandbox/requirements-projects.txt" in result["summary"]


@pytest.mark.parametrize("name", ["../task_8/project", "projeto", "project_x", 7, ""])
def test_runner_rejects_bad_project_names(dirs, name):
    result = _request(dirs, {"project": name})
    assert (result["status"], result["summary"]) == ("error", "pedido inválido")


def test_runner_reports_missing_copy(dirs):
    result = _request(dirs, {"project": "project_4"})
    assert result["status"] == "error" and "não encontrada" in result["summary"]


def test_astro_requests_project_tests_end_to_end(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    copy = _project(workspace / "task_7" / "project")
    assert sandbox_tests.run_sandbox_project_tests(7, copy) is None  # sandbox off

    monkeypatch.setenv("ASTRO_SANDBOX_TESTS", "true")
    results = sandbox_tests._results_dir()
    waited = []

    def fake_wait(task_id, timeout=None):
        waited.append(timeout)
        assert json.loads((results / "task_7.request").read_text(encoding="utf-8")) == {
            "project": "project"}
        runner.handle_request(results / f"task_{task_id}.request", workspace, results)
        return json.loads((results / f"task_{task_id}.json").read_text(encoding="utf-8"))

    with mock.patch.object(sandbox_tests, "wait_for_result", fake_wait), \
            mock.patch.object(sandbox_tests.logger, "warning") as warning:
        result = sandbox_tests.run_sandbox_project_tests(7, copy)
    assert result["status"] == "passed"
    assert waited == [180]
    assert warning.call_args.args[1:4] == (7, "project", "passed")


# ---------------------------------------------------------------- orchestration

def _answer(services):
    return f"### FILE: services.py\n```python\n{services}```\n"


@pytest.fixture
def office(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    monkeypatch.setenv("ASTRO_PROJECTS_DIR", str(tmp_path / "projects"))
    _project(tmp_path / "projects" / "romaneios", services=SERVICES_BAD)
    return tmp_path


def _orchestrate(office, sandbox_results, engineer_answers):
    from app.core import orchestrator

    task_id = storage.create_task("Implement the backend API", "Status CRITICO em services.py",
                                  NOW, project="romaneios")
    prompts, answers, tested = [], iter(engineer_answers), []

    def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None,
              limits=None):
        if agent_id == "software_engineer":
            prompts.append(task)
            response = next(answers)
        else:
            response = f"out {agent_id} (não executado)"
        return {"agent_id": agent_id, "agent_name": agent_id, "provider": "ollama",
                "model": model, "status": "completed", "response": response}

    results = iter(sandbox_results)

    def sandbox(task_id, project_dir, tests=None):
        tested.append(Path(project_dir).name if tests is None
                      else (Path(project_dir).name, tuple(tests)))
        return next(results)

    env = {"AI_PROVIDER": "ollama", "OLLAMA_CORRECTION_ENABLED": "true"}
    with mock.patch.dict("os.environ", env), \
            mock.patch.object(orchestrator, "run_agent", side_effect=agent), \
            mock.patch.object(orchestrator, "run_sandbox_project_tests", side_effect=sandbox):
        result = orchestrator.orchestrate_task(task_id)
    return task_id, result, prompts, tested


def test_failing_project_suite_gets_a_project_correction(office):
    failed = {"status": "failed", "summary": "1 failed", "output": "E   AssertionError: NORMAL"}
    passed = {"status": "passed", "summary": "1 passed", "output": ""}
    task_id, result, prompts, tested = _orchestrate(
        office, [failed, passed], [_answer(SERVICES_BAD), _answer(SERVICES_OK)])

    assert tested == ["project", "project_2"]
    correction = prompts[1]
    assert "A suíte pytest do projeto falhou com a sua mudança (1 failed)" in correction
    assert "E   AssertionError: NORMAL" in correction
    assert "Projeto existente: romaneios" in correction and "### FILE: caminho/relativo" in correction
    assert "TODOS os arquivos que mudam" in correction
    engineer = next(e for e in result["executions"] if e["agent_id"] == "software_engineer")
    assert engineer["sandbox_tests"]["status"] == "passed"
    assert "decision" not in result
    fixed = office / "workspace" / f"task_{task_id}" / "project_2" / "services.py"
    assert "CRITICO" in fixed.read_text(encoding="utf-8")


def test_project_suite_still_failing_needs_a_human(office):
    failed = {"status": "failed", "summary": "1 failed", "output": "E   AssertionError"}
    task_id, result, _prompts, tested = _orchestrate(
        office, [failed, failed], [_answer(SERVICES_BAD), _answer(SERVICES_BAD)])
    assert tested == ["project", "project_2"]
    assert result["decision"]["code"] == "SANDBOX_TESTS_FAILED"
    assert storage.get_task(task_id)["needs_human_reason"]


def test_missing_dependencies_do_not_trigger_a_correction(office):
    missing = {"status": "error", "output": "",
               "summary": "dependências faltando no sandbox: pandas"}
    _task_id, result, prompts, tested = _orchestrate(
        office, [missing], [_answer(SERVICES_OK)])
    assert tested == ["project"] and len(prompts) == 1
    assert result["decision"]["code"] == "SANDBOX_TESTS_FAILED"


# ---------------------------------------------------------------- S7-09: existing tests changed

def _answer_files(services, tests):
    return (f"### FILE: services.py\n```python\n{services}```\n"
            f"### FILE: tests/test_services.py\n```python\n{tests}```\n")


def test_changing_an_existing_test_needs_a_human_even_when_pytest_passes(office):
    passed = {"status": "passed", "summary": "1 passed", "output": ""}
    weakened = SUITE.replace("== 'CRITICO'", "in ('CRITICO', 'NORMAL')")
    task_id, result, _prompts, _tested = _orchestrate(
        office, [passed], [_answer_files(SERVICES_OK, weakened)])
    assert result["decision"]["code"] == "PROJECT_TESTS_CHANGED"
    reason = storage.get_task(task_id)["needs_human_reason"]
    assert "tests/test_services.py (1 linha)" in reason
    assert storage.get_task(task_id)["status"] == "completed"


EXTENDED = SUITE + "\n\ndef test_normal():\n    assert status(1) == 'NORMAL'\n"


def test_only_adding_tests_that_see_the_change_does_not_need_a_human(office):
    passed = {"status": "passed", "summary": "2 passed", "output": ""}
    on_original = {"status": "failed", "summary": "1 failed", "output": ""}
    task_id, result, _prompts, tested = _orchestrate(
        office, [passed, on_original], [_answer_files(SERVICES_OK, EXTENDED)])
    assert tested == ["project", ("baseline", ("tests/test_services.py",))]
    assert "decision" not in result
    assert storage.get_task(task_id)["needs_human_reason"] is None

    # S7-10: the baseline is the ORIGINAL project plus the new test file
    baseline = office / "workspace" / f"task_{task_id}" / "baseline"
    assert (baseline / "services.py").read_text(encoding="utf-8") == SERVICES_BAD
    assert (baseline / "tests" / "test_services.py").read_text(encoding="utf-8") == EXTENDED


def test_new_tests_that_also_pass_on_the_original_need_a_human(office):
    passed = {"status": "passed", "summary": "2 passed", "output": ""}
    task_id, result, _prompts, _tested = _orchestrate(
        office, [passed, passed], [_answer_files(SERVICES_OK, EXTENDED)])
    assert result["decision"]["code"] == "PROJECT_TESTS_NOT_COVERING"
    reason = storage.get_task(task_id)["needs_human_reason"]
    assert "também passam no projeto original" in reason and "tests/test_services.py" in reason
    assert storage.get_task(task_id)["status"] == "completed"


def test_no_baseline_without_new_tests_or_when_the_suite_failed(office):
    passed = {"status": "passed", "summary": "1 passed", "output": ""}
    _task_id, result, _prompts, tested = _orchestrate(office, [passed], [_answer(SERVICES_OK)])
    assert tested == ["project"] and "decision" not in result

    failed = {"status": "failed", "summary": "1 failed", "output": ""}
    _task_id, result, _prompts, tested = _orchestrate(
        office, [failed, failed],
        [_answer_files(SERVICES_BAD, EXTENDED), _answer_files(SERVICES_BAD, EXTENDED)])
    assert all(isinstance(name, str) for name in tested)  # no baseline run
    assert result["decision"]["code"] == "SANDBOX_TESTS_FAILED"


def test_runner_runs_only_the_requested_test_files_on_the_baseline(dirs):
    root = _project(dirs[0] / "task_7" / "baseline", services=SERVICES_BAD)
    (root / "tests" / "test_new.py").write_text(
        "from services import status\n\n\ndef test_normal():\n    assert status(1) == 'NORMAL'\n",
        encoding="utf-8")
    result = _request(dirs, {"project": "baseline", "tests": ["tests/test_new.py"]})
    assert result["status"] == "passed" and "1 passed" in result["summary"]  # suite skipped

    for bad in (["../x/test_a.py"], ["tests/helpers.py"], "tests/test_new.py", [],
                ["/abs/test_a.py"], ["tests//test_a.py"]):
        assert _request(dirs, {"project": "baseline", "tests": bad})["status"] == "error"


def test_is_test_file():
    from app.core.projects import is_test_file
    assert is_test_file("tests/test_core.py") and is_test_file("tests/helpers.py")
    assert is_test_file("pkg/test_x.py") and is_test_file("x_test.py")
    assert not is_test_file("core.py") and not is_test_file("testing_tools.py")
