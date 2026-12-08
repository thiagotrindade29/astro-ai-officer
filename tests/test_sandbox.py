import importlib.util
import json
from pathlib import Path
from unittest import mock

import pytest

from app.core import sandbox_tests


_RUNNER_PATH = Path(__file__).resolve().parents[1] / "sandbox" / "runner.py"
_spec = importlib.util.spec_from_file_location("sandbox_runner", _RUNNER_PATH)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


PASSING = "def soma(a, b):\n    return a + b\n\ndef test_soma():\n    assert soma(2, 3) == 5\n"
FAILING = "def soma(a, b):\n    return a - b\n\ndef test_soma():\n    assert soma(2, 3) == 5\n"


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "workspace"
    results = tmp_path / "results"
    (workspace / "task_7").mkdir(parents=True)
    results.mkdir()
    return workspace, results


def _request(dirs, code, file_name="engenheiro.py", timeout=30):
    workspace, results = dirs
    if code is not None:
        (workspace / "task_7" / file_name).write_text(code, encoding="utf-8")
    request = results / "task_7.request"
    request.write_text(json.dumps({"file": file_name}), encoding="utf-8")
    result = runner.handle_request(request, workspace, results, timeout=timeout)
    assert not request.exists()
    assert json.loads((results / "task_7.json").read_text(encoding="utf-8")) == result
    return result


def test_runner_reports_passed_tests(dirs):
    result = _request(dirs, PASSING)
    assert result["status"] == "passed"
    assert "1 passed" in result["summary"]


def test_runner_reports_failed_tests(dirs):
    result = _request(dirs, FAILING)
    assert result["status"] == "failed"
    assert "1 failed" in result["summary"]


def test_runner_skips_code_without_tests(dirs):
    assert _request(dirs, "def soma(a, b):\n    return a + b\n")["status"] == "no_tests"


def test_runner_reports_timeout(dirs):
    code = "import time\n\ndef test_lento():\n    time.sleep(10)\n"
    assert _request(dirs, code, timeout=2)["status"] == "timeout"


def test_runner_rejects_path_traversal_and_non_python(dirs):
    for name in ("../../etc/passwd", "engenheiro.html", "outro.py"):
        assert _request(dirs, None, file_name=name)["status"] == "error"


def test_runner_reports_missing_file(dirs):
    assert _request(dirs, None)["status"] == "error"


def test_runner_does_not_touch_workspace(dirs):
    workspace, _ = dirs
    _request(dirs, PASSING)
    assert sorted(p.name for p in (workspace / "task_7").iterdir()) == ["engenheiro.py"]


def test_run_sandbox_tests_is_off_by_default(tmp_path):
    code = tmp_path / "engenheiro.py"
    code.write_text(PASSING, encoding="utf-8")
    assert sandbox_tests.run_sandbox_tests(7, code) is None
    assert not Path(sandbox_tests._results_dir()).exists()


def test_request_skips_non_python_and_missing_code(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRO_SANDBOX_TESTS", "true")
    assert sandbox_tests.run_sandbox_tests(7, None) is None
    assert sandbox_tests.run_sandbox_tests(7, tmp_path / "engenheiro.html") is None


def test_request_writes_file_and_clears_old_result(monkeypatch):
    results = sandbox_tests._results_dir()
    results.mkdir(parents=True)
    (results / "task_7.json").write_text('{"status": "passed"}', encoding="utf-8")
    assert sandbox_tests.request_tests(7, Path("workspace/task_7/engenheiro_2.py"))
    assert json.loads((results / "task_7.request").read_text()) == {"file": "engenheiro_2.py"}
    assert not (results / "task_7.json").exists()


def test_wait_returns_unavailable_after_timeout():
    clock = iter([0, 0.5, 1.0, 2.5]).__next__
    result = sandbox_tests.wait_for_result(7, timeout=2, sleep=lambda _: None, clock=clock)
    assert result["status"] == "unavailable"


def test_end_to_end_request_runner_and_log(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRO_SANDBOX_TESTS", "true")
    workspace = tmp_path / "workspace"
    code = workspace / "task_7" / "engenheiro.py"
    code.parent.mkdir(parents=True)
    code.write_text(PASSING, encoding="utf-8")
    results = sandbox_tests._results_dir()

    def fake_wait(task_id):
        runner.handle_request(results / f"task_{task_id}.request", workspace, results)
        return json.loads((results / f"task_{task_id}.json").read_text(encoding="utf-8"))

    with mock.patch.object(sandbox_tests, "wait_for_result", fake_wait), \
            mock.patch.object(sandbox_tests.logger, "warning") as warning:
        result = sandbox_tests.run_sandbox_tests(7, code)
    assert result["status"] == "passed"
    warning.assert_called_once()
    assert warning.call_args.args[:5] == (
        "sandbox_tests task_id=%s file=%s status=%s summary=%s",
        7, "engenheiro.py", "passed", result["summary"],
    )


def test_runner_writes_heartbeat_atomically(dirs):
    _, results = dirs
    runner.write_heartbeat(results, now=lambda: 1000.5)
    assert json.loads((results / "heartbeat.json").read_text(encoding="utf-8")) == {"at": 1000.5}
    assert not (results / "heartbeat.json.partial").exists()


def test_runner_heartbeat_never_raises(tmp_path):
    runner.write_heartbeat(tmp_path / "missing_dir", now=lambda: 1.0)


def test_sandbox_health_states(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRO_SANDBOX_RESULTS_DIR", str(tmp_path))
    monkeypatch.delenv("ASTRO_SANDBOX_TESTS", raising=False)
    assert sandbox_tests.sandbox_health()["status"] == "disabled"

    monkeypatch.setenv("ASTRO_SANDBOX_TESTS", "true")
    missing = sandbox_tests.sandbox_health()
    assert (missing["status"], missing["age_seconds"]) == ("offline", None)

    runner.write_heartbeat(tmp_path, now=lambda: 1000.0)
    ready = sandbox_tests.sandbox_health(now=lambda: 1012.0)
    assert (ready["status"], ready["age_seconds"]) == ("ready", 12.0)
    stale = sandbox_tests.sandbox_health(now=lambda: 1021.0)
    assert (stale["status"], stale["age_seconds"]) == ("offline", 21.0)
    assert "astro-sandbox" in stale["message"]

    (tmp_path / "heartbeat.json").write_text("not json", encoding="utf-8")
    assert sandbox_tests.sandbox_health()["status"] == "offline"


def test_health_sandbox_route(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import routes

    monkeypatch.setenv("ASTRO_SANDBOX_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("ASTRO_SANDBOX_TESTS", "true")
    runner.write_heartbeat(tmp_path)
    app = FastAPI()
    app.include_router(routes.router)
    response = TestClient(app).get("/health/sandbox")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
