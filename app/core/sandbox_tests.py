"""Ask the isolated astro-sandbox container to run pytest on saved engineer code.

The Astro container never executes generated code: it only drops a request file
in a shared folder and waits for the sandbox's JSON result. Best effort only.
"""

import json
import logging
import os
import time
from pathlib import Path


logger = logging.getLogger(__name__)

_DEFAULT_WAIT_SECONDS = 60


def sandbox_enabled():
    return os.getenv("ASTRO_SANDBOX_TESTS", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _results_dir():
    return Path(os.getenv("ASTRO_SANDBOX_RESULTS_DIR", "sandbox_results"))


def _wait_seconds():
    try:
        return max(1, int(os.getenv("ASTRO_SANDBOX_WAIT_SECONDS", _DEFAULT_WAIT_SECONDS)))
    except ValueError:
        return _DEFAULT_WAIT_SECONDS


HEARTBEAT_MAX_AGE_SECONDS = 20


def sandbox_health(now=time.time):
    """{"status": ready/offline/disabled, "message", "age_seconds"} from the runner heartbeat."""
    if not sandbox_enabled():
        return {"status": "disabled", "age_seconds": None,
                "message": "Sandbox tests are off (ASTRO_SANDBOX_TESTS)."}
    try:
        data = json.loads((_results_dir() / "heartbeat.json").read_text(encoding="utf-8"))
        age = max(0.0, now() - float(data["at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "offline", "age_seconds": None,
                "message": "Sandbox runner has not reported (is astro-sandbox running?)."}
    if age > HEARTBEAT_MAX_AGE_SECONDS:
        return {"status": "offline", "age_seconds": round(age, 1),
                "message": f"Sandbox runner silent for {int(age)}s (is astro-sandbox running?)."}
    return {"status": "ready", "age_seconds": round(age, 1),
            "message": "Sandbox runner is up; pytest results will be collected."}


def request_tests(task_id, code_path):
    """Write task_<id>.request for a saved .py file. Returns False when not applicable."""
    if code_path is None or Path(code_path).suffix != ".py":
        return False
    directory = _results_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"task_{task_id}.json").unlink(missing_ok=True)
    partial = directory / f"task_{task_id}.request.partial"
    partial.write_text(json.dumps({"file": Path(code_path).name}), encoding="utf-8")
    os.replace(partial, directory / f"task_{task_id}.request")
    return True


def wait_for_result(task_id, timeout=None, poll=1.0, sleep=time.sleep, clock=time.monotonic):
    """Return the sandbox result dict, or {"status": "unavailable"} after timeout."""
    target = _results_dir() / f"task_{task_id}.json"
    deadline = clock() + (timeout if timeout is not None else _wait_seconds())
    while True:
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if clock() >= deadline:
            return {"status": "unavailable", "summary": "sandbox não respondeu"}
        sleep(poll)


_DEFAULT_PROJECT_WAIT_SECONDS = 180


def _project_wait_seconds():
    try:
        return max(1, int(os.getenv("ASTRO_SANDBOX_PROJECT_WAIT_SECONDS",
                                    _DEFAULT_PROJECT_WAIT_SECONDS)))
    except ValueError:
        return _DEFAULT_PROJECT_WAIT_SECONDS


def request_project_tests(task_id, project_dir, tests=None):
    """Write task_<id>.request asking for the suite of a project copy (S7-03), or only the
    given test files (S7-10)."""
    directory = _results_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"task_{task_id}.json").unlink(missing_ok=True)
    partial = directory / f"task_{task_id}.request.partial"
    payload = {"project": Path(project_dir).name}
    if tests:
        payload["tests"] = list(tests)
    partial.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(partial, directory / f"task_{task_id}.request")


def run_sandbox_project_tests(task_id, project_dir, tests=None):
    """Run the project's pytest suite on workspace/task_<id>/project[_n] (or only `tests`,
    S7-10). None when disabled."""
    if not sandbox_enabled() or project_dir is None:
        return None
    request_project_tests(task_id, project_dir, tests)
    result = wait_for_result(task_id, timeout=_project_wait_seconds())
    logger.warning(
        "sandbox_tests task_id=%s file=%s status=%s summary=%s",
        task_id, Path(project_dir).name, result.get("status"), result.get("summary", ""),
    )
    return result


def run_sandbox_tests(task_id, code_path):
    """Request, wait and log. Returns the result dict, or None when disabled/not Python."""
    if not sandbox_enabled() or not request_tests(task_id, code_path):
        return None
    result = wait_for_result(task_id)
    logger.warning(
        "sandbox_tests task_id=%s file=%s status=%s summary=%s",
        task_id, Path(code_path).name, result.get("status"), result.get("summary", ""),
    )
    return result
