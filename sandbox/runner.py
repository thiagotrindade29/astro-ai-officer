"""Isolated pytest runner for code written by the software engineer agent.

Runs inside the astro-sandbox container: no network, read-only workspace,
no Linux capabilities, memory/CPU/process limits. Standard library + pytest, plus the
dependencies of the projects in requirements-projects.txt (installed at build time).

Protocol (shared folder RESULTS_DIR):
  Astro writes   task_<id>.request  -> {"file": "engenheiro.py"}
                                    or {"project": "project_2"}  (S7-03: the whole
                                       project copy, with its own test suite)
                                    or {"project": "baseline", "tests": ["tests/test_x.py"]}
                                       (S7-10: only those files, on the original project
                                       plus the new tests)
  Runner writes  task_<id>.json     -> {"status": ..., "summary": ..., "output": ...}
and removes the request.
"""

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


WORKSPACE_DIR = Path(os.getenv("SANDBOX_WORKSPACE_DIR", "/workspace"))
RESULTS_DIR = Path(os.getenv("SANDBOX_RESULTS_DIR", "/results"))
TEST_TIMEOUT = int(os.getenv("SANDBOX_TEST_TIMEOUT", "30"))
PROJECT_TEST_TIMEOUT = int(os.getenv("SANDBOX_PROJECT_TEST_TIMEOUT", "120"))
POLL_SECONDS = float(os.getenv("SANDBOX_POLL_SECONDS", "1"))
OUTPUT_LIMIT = 2000

_REQUEST = re.compile(r"^task_([1-9]\d{0,8})\.request$")
_CODE_FILE = re.compile(r"^engenheiro(?:_\d{1,2})?\.py$")
_HAS_TEST = re.compile(r"^\s*def\s+test_\w*\s*\(", re.MULTILINE)
_PROJECT_DIR = re.compile(r"^(?:project(?:_\d{1,2})?|baseline)$")
# S7-10: test files to run instead of the whole suite (relative to the project root)
_TEST_FILE = re.compile(r"^(?:[A-Za-z0-9_.-]+/)*(?:test_[A-Za-z0-9_]*|[A-Za-z0-9_]+_test)\.py$")
MAX_TEST_FILES = 20
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__",
              ".pytest_cache", ".mypy_cache", ".tox"}


def _summary(output):
    lines = [line.strip("= ").strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def run_tests(code_path, timeout=TEST_TIMEOUT):
    """Run pytest on a copy of code_path in a throwaway folder. Never raises."""
    try:
        code = code_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"status": "error", "summary": "arquivo de código não encontrado", "output": ""}
    if not _HAS_TEST.search(code):
        return {"status": "no_tests", "summary": "nenhuma função def test_ no código", "output": ""}

    work = Path(tempfile.mkdtemp(prefix="run_"))
    try:
        shutil.copyfile(code_path, work / code_path.name)
        env = _base_env(work)
        # Only pytest itself: no third-party plugins are loaded.
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", code_path.name],
                cwd=work, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "summary": f"passou de {timeout}s", "output": ""}
        output = (completed.stdout + completed.stderr)[-OUTPUT_LIMIT:]
        status = {0: "passed", 1: "failed", 5: "no_tests"}.get(completed.returncode, "error")
        return {"status": status, "summary": _summary(output), "output": output}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _base_env(home):
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if "SYSTEMROOT" in os.environ:  # needed by Python on Windows (local tests)
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def missing_requirements(project_dir):
    """Names in the project's requirements.txt that are not installed in the sandbox."""
    try:
        lines = (project_dir / "requirements.txt").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    missing = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        match = _REQUIREMENT.match(line) if line and not line.startswith("-") else None
        if not match:
            continue
        try:
            importlib.metadata.distribution(match.group(1))
        except importlib.metadata.PackageNotFoundError:
            missing.append(match.group(1))
    return missing


def _has_project_tests(project_dir):
    for directory, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if any(f.endswith(".py") and (f.startswith("test_") or f.endswith("_test.py"))
               for f in files):
            return True
    return False


def _valid_test_files(test_files):
    """The list when every entry is a safe relative test_*.py / *_test.py path, else None."""
    if (not isinstance(test_files, list) or not test_files
            or len(test_files) > MAX_TEST_FILES):
        return None
    for name in test_files:
        if (not isinstance(name, str) or not _TEST_FILE.match(name)
                or any(part in ("", ".", "..") for part in name.split("/"))):
            return None
    return test_files


def run_project_tests(project_dir, timeout=PROJECT_TEST_TIMEOUT, test_files=None):
    """Run the project's own pytest suite on a throwaway copy of project_dir. Never raises.

    test_files: run only these (validated by handle_request) instead of the whole suite."""
    if not project_dir.is_dir():
        return {"status": "error", "summary": "cópia do projeto não encontrada", "output": ""}
    missing = missing_requirements(project_dir)
    if missing:
        return {"status": "error", "output": "",
                "summary": "dependências faltando no sandbox: " + ", ".join(missing)
                + " (adicione em sandbox/requirements-projects.txt e rode "
                "docker compose build astro-sandbox)"}
    if not _has_project_tests(project_dir):
        return {"status": "no_tests", "summary": "nenhum arquivo test_*.py no projeto",
                "output": ""}

    work = Path(tempfile.mkdtemp(prefix="project_"))
    try:
        root = work / "project"
        try:
            shutil.copytree(project_dir, root, symlinks=False,
                            ignore=lambda _d, names: [n for n in names if n in _SKIP_DIRS])
        except (OSError, shutil.Error):
            return {"status": "error", "summary": "não foi possível copiar o projeto",
                    "output": ""}
        env = _base_env(work)
        env["PYTHONPATH"] = str(root)  # tests import the project's modules from the root
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                 *(test_files or [])],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "summary": f"passou de {timeout}s", "output": ""}
        output = (completed.stdout + completed.stderr)[-OUTPUT_LIMIT:]
        status = {0: "passed", 1: "failed", 5: "no_tests"}.get(completed.returncode, "error")
        return {"status": status, "summary": _summary(output), "output": output}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write_result(task_id, result, results_dir):
    target = results_dir / f"task_{task_id}.json"
    partial = results_dir / f"task_{task_id}.json.partial"
    partial.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, target)


def handle_request(request_path, workspace_dir=WORKSPACE_DIR, results_dir=RESULTS_DIR,
                   timeout=TEST_TIMEOUT, project_timeout=PROJECT_TEST_TIMEOUT):
    match = _REQUEST.match(request_path.name)
    if not match:
        return None
    task_id = int(match.group(1))
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        file_name = request.get("file", "")
        project = request.get("project")
    except (OSError, ValueError, AttributeError):
        file_name, project = "", None
    task_dir = workspace_dir / f"task_{task_id}"
    if project is not None:
        test_files = request.get("tests")
        if test_files is not None:
            test_files = _valid_test_files(test_files)
        if (isinstance(project, str) and _PROJECT_DIR.match(project)
                and (test_files is not None or request.get("tests") is None)):
            result = run_project_tests(task_dir / project, timeout=project_timeout,
                                       test_files=test_files)
        else:
            result = {"status": "error", "summary": "pedido inválido", "output": ""}
    elif not isinstance(file_name, str) or not _CODE_FILE.match(file_name):
        result = {"status": "error", "summary": "pedido inválido", "output": ""}
    else:
        result = run_tests(task_dir / file_name, timeout=timeout)
    result["task_id"] = task_id
    _write_result(task_id, result, results_dir)
    request_path.unlink(missing_ok=True)
    print(f"sandbox_tests task_id={task_id} status={result['status']}", flush=True)
    return result


HEARTBEAT_SECONDS = 5


def write_heartbeat(results_dir=RESULTS_DIR, now=time.time):
    """Tell Astro the runner is alive (results_dir/heartbeat.json). Never raises."""
    try:
        partial = results_dir / "heartbeat.json.partial"
        partial.write_text(json.dumps({"at": now()}), encoding="utf-8")
        os.replace(partial, results_dir / "heartbeat.json")
    except OSError as error:
        print(f"sandbox_heartbeat_error error={error}", flush=True)


def main():
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"sandbox runner ready results={RESULTS_DIR}", flush=True)
    last_heartbeat = 0.0
    while True:
        if time.monotonic() - last_heartbeat >= HEARTBEAT_SECONDS:
            write_heartbeat()
            last_heartbeat = time.monotonic()
        for request_path in sorted(RESULTS_DIR.glob("task_*.request")):
            try:
                handle_request(request_path)
            except Exception as error:  # keep serving other requests
                print(f"sandbox_runner_error file={request_path.name} error={error}", flush=True)
                request_path.unlink(missing_ok=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
