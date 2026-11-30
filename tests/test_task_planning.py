import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


# The project declares OpenAI as a dependency, but orchestration planning uses
# the mock provider. Keep this test module runnable in minimal local installs.
try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    openai_stub = types.ModuleType("openai")
    openai_stub.OpenAI = object
    sys.modules["openai"] = openai_stub

from app.core import orchestrator
from app.core.planner import create_execution_plan
from app.memory import storage


def make_task(title, description=""):
    return {"id": 17, "title": title, "description": description}


class PlannerSelectionTests(unittest.TestCase):
    def agent_ids(self, title, description=""):
        plan = create_execution_plan(make_task(title, description))
        self.assertEqual(plan["status"], "planned")
        self.assertTrue(plan["reasoning_summary"])
        return [agent["agent_id"] for agent in plan["agents"]]

    def test_ui_ux_only(self):
        self.assertEqual(self.agent_ids("Design a visual layout for the dashboard"), ["ui_ux_designer"])

    def test_software_engineer_then_qa(self):
        self.assertEqual(self.agent_ids("Build an API for the backend"), ["software_engineer", "qa_engineer"])

    def test_full_interface_implementation_sequence(self):
        self.assertEqual(
            self.agent_ids("Design and implement the user interface"),
            ["ui_ux_designer", "software_engineer", "qa_engineer"],
        )

    def test_explicit_testing_does_not_add_engineering_without_code_work(self):
        self.assertEqual(self.agent_ids("Test the API response and validate output"), ["qa_engineer"])

    def test_ambiguous_task_uses_safe_fallback(self):
        plan = create_execution_plan(make_task("Help with this request"))
        self.assertEqual(
            [agent["agent_id"] for agent in plan["agents"]],
            ["software_engineer", "qa_engineer"],
        )
        self.assertIn("fallback", plan["reasoning_summary"])


class OrchestratorPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        self.calls = []
        self.call_lock = threading.Lock()
        self.fail_agent = None
        self.delay = 0
        self.observed_plan_statuses = []

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def create_pending_task(self, title, description="Task description"):
        return storage.create_task(
            title, description, datetime.now(timezone.utc).isoformat()
        )

    def recording_runner(self, agent_id, task, task_id=None):
        with self.call_lock:
            self.calls.append((agent_id, task, task_id))
            self.observed_plan_statuses.append(storage.get_task_plan(task_id)["status"])
        if self.delay:
            time.sleep(self.delay)

        now = datetime.now(timezone.utc).isoformat()
        execution_id = storage.create_execution(task_id, agent_id, task, now)
        if agent_id == self.fail_agent:
            storage.finish_execution(
                execution_id, "failed", None, "simulated failure",
                datetime.now(timezone.utc).isoformat(),
            )
            raise RuntimeError("simulated failure")

        output = f"output from {agent_id}"
        storage.finish_execution(
            execution_id, "completed", output, None,
            datetime.now(timezone.utc).isoformat(),
        )
        return {
            "agent_id": agent_id,
            "agent_name": agent_id,
            "provider": "mock",
            "model": "mock-v1",
            "status": "completed",
            "response": output,
        }

    def test_only_planned_agents_run_and_outputs_are_forwarded(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner):
            response = orchestrator.orchestrate_task(task_id)

        expected = ["software_engineer", "qa_engineer"]
        self.assertEqual(response["workflow"], expected)
        self.assertEqual([call[0] for call in self.calls], expected)
        self.assertTrue(all(call[2] == task_id for call in self.calls))
        self.assertIn("output from software_engineer", self.calls[1][1])
        self.assertEqual(response["plan"]["status"], "completed")
        self.assertEqual(response["plan"]["execution_order"], expected)
        self.assertEqual(
            [agent["agent_id"] for agent in response["plan"]["selected_agents"]],
            expected,
        )
        self.assertTrue(response["plan"]["plan_id"])
        self.assertTrue(response["plan"]["created_at"])
        self.assertEqual(self.observed_plan_statuses, ["executing", "executing"])
        self.assertEqual(storage.get_task(task_id)["status"], "completed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "completed")
        rows = list(reversed(storage.get_executions(task_id=task_id)))
        self.assertEqual([row["agent_id"] for row in rows], expected)
        self.assertEqual(response["plan"]["execution_order"], [row["agent_id"] for row in rows])

    def test_design_task_excludes_other_agents(self):
        task_id = self.create_pending_task("Design the visual layout")
        with patch.object(orchestrator, "run_agent", self.recording_runner):
            response = orchestrator.orchestrate_task(task_id)
        self.assertEqual(response["workflow"], ["ui_ux_designer"])
        self.assertEqual([call[0] for call in self.calls], ["ui_ux_designer"])

    def test_full_plan_executes_in_selected_order(self):
        task_id = self.create_pending_task("Design and implement the user interface")
        with patch.object(orchestrator, "run_agent", self.recording_runner):
            response = orchestrator.orchestrate_task(task_id)
        expected = ["ui_ux_designer", "software_engineer", "qa_engineer"]
        self.assertEqual(response["workflow"], expected)
        self.assertEqual([call[0] for call in self.calls], expected)
        self.assertIn("output from ui_ux_designer", self.calls[1][1])
        self.assertIn("output from software_engineer", self.calls[2][1])

    def test_failure_stops_work_and_marks_task_failed(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "qa_engineer"
        with patch.object(orchestrator, "run_agent", self.recording_runner):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(raised.exception.agent_id, "qa_engineer")
        self.assertEqual([call[0] for call in self.calls], ["software_engineer", "qa_engineer"])
        self.assertEqual(storage.get_task(task_id)["status"], "failed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "failed")
        self.assertEqual(raised.exception.plan["status"], "failed")
        self.assertTrue(all(status == "executing" for status in self.observed_plan_statuses))
        rows = list(reversed(storage.get_executions(task_id=task_id)))
        self.assertEqual([row["status"] for row in rows], ["completed", "failed"])

    def test_plan_retrieval_and_missing_task_or_plan(self):
        task_id = self.create_pending_task("Design a UI")
        self.assertIsNone(storage.get_task_plan(task_id))
        self.assertIsNone(storage.get_task_plan(-1))

        original_claim = storage.claim_task_and_start_plan

        def verify_planned_then_claim(task_id, updated_at):
            self.assertEqual(storage.get_task_plan(task_id)["status"], "planned")
            return original_claim(task_id, updated_at)

        with patch.object(orchestrator, "run_agent", self.recording_runner):
            with patch.object(
                orchestrator,
                "claim_task_and_start_plan",
                side_effect=verify_planned_then_claim,
            ):
                response = orchestrator.orchestrate_task(task_id)
        persisted = storage.get_task_plan(task_id)
        self.assertEqual(persisted["plan_id"], response["plan"]["plan_id"])
        self.assertEqual(persisted["selected_agents"], response["plan"]["selected_agents"])
        self.assertEqual(persisted["execution_order"], ["ui_ux_designer"])
        self.assertEqual(persisted["status"], "completed")

        with self.assertRaises(orchestrator.TaskNotFoundError):
            orchestrator.orchestrate_task(-1)

    def test_status_persistence_failure_is_reported(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"
        with patch.object(orchestrator, "run_agent", self.recording_runner), patch.object(
            orchestrator, "transition_task_and_plan_status", side_effect=RuntimeError("database unavailable")
        ):
            with self.assertRaises(orchestrator.TaskStatusPersistenceError):
                orchestrator.orchestrate_task(task_id)
        self.assertEqual(storage.get_task(task_id)["status"], "in_progress")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "executing")

    def test_concurrent_claim_runs_one_plan(self):
        task_id = self.create_pending_task("Implement the API")
        self.delay = 0.04

        def start():
            try:
                orchestrator.orchestrate_task(task_id)
                return "completed"
            except orchestrator.TaskNotEligibleError:
                return "rejected"

        with patch.object(orchestrator, "run_agent", self.recording_runner):
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda _: start(), range(2)))

        self.assertEqual(sorted(outcomes), ["completed", "rejected"])
        self.assertEqual(len(storage.get_executions(task_id=task_id)), 2)


if __name__ == "__main__":
    unittest.main()
