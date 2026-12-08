"""Isolated pytest runner for code written by the software engineer agent.

Runs inside the astro-sandbox container: no network, read-only workspace,
no Linux capabilities, memory/CPU/process limits. Standard library + pytest only.

Protocol (shared folder RESULTS_DIR):
  Astro writes   task_<id>.request  -> {"file": "engenheiro.py"}
  Runner writes  task_<id>.json     -> {"status": ..., "summary": ..., "output": ...}
and removes the request.
"""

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
POLL_SECONDS = float(os.getenv("SANDBOX_POLL_SECONDS", "1"))
OUTPUT_LIMIT = 2000

_REQUEST = re.compile(r"^task_([1-9]\d{0,8})\.request$")
_CODE_FILE = re.compile(r"^engenheiro(?:_\d{1,2})?\.py$")
_HAS_TEST = re.compile(r"^\s*def\s+test_\w*\s*\(", re.MULTILINE)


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
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(work),
            "PYTHONDONTWRITEBYTECODE": "1",
            # Only pytest itself: no third-party plugins are loaded.
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        if "SYSTEMROOT" in os.environ:  # needed by Python on Windows (local tests)
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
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


def _write_result(task_id, result, results_dir):
    target = results_dir / f"task_{task_id}.json"
    partial = results_dir / f"task_{task_id}.json.partial"
    partial.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, target)


def handle_request(request_path, workspace_dir=WORKSPACE_DIR, results_dir=RESULTS_DIR,
                   timeout=TEST_TIMEOUT):
    match = _REQUEST.match(request_path.name)
    if not match:
        return None
    task_id = int(match.group(1))
    try:
        file_name = json.loads(request_path.read_text(encoding="utf-8")).get("file", "")
    except (OSError, ValueError, AttributeError):
        file_name = ""
    if not isinstance(file_name, str) or not _CODE_FILE.match(file_name):
        result = {"status": "error", "summary": "pedido inválido", "output": ""}
    else:
        result = run_tests(workspace_dir / f"task_{task_id}" / file_name, timeout=timeout)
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
