import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    openai_stub = types.ModuleType("openai")
    openai_stub.OpenAI = object
    sys.modules["openai"] = openai_stub

from app.core import dashboard
from app.memory import storage


class DashboardAggregationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def create_task(self, title, status="pending"):
        now = datetime.now(timezone.utc).isoformat()
        task_id = storage.create_task(title, "Dashboard test task", now)
        if status != "pending":
            storage.update_task_status(task_id, status, now)
        return task_id

    def create_execution(
        self, agent_id, task_id=None, status="completed", started_at=None,
        finished_at=None,
    ):
        started_at = started_at or datetime.now(timezone.utc).isoformat()
        execution_id = storage.create_execution(
            task_id, agent_id, "private input should not be exposed", started_at
        )
        if status != "running":
            storage.finish_execution(
                execution_id,
                status,
                "private output should not be exposed",
                "private error should not be exposed" if status == "failed" else None,
                finished_at or datetime.now(timezone.utc).isoformat(),
            )
        return execution_id

    def test_overview_metrics_and_read_only_integrity(self):
        self.create_task("Pending")
        self.create_task("Running", "in_progress")
        self.create_task("Done", "completed")
        self.create_task("Failed", "failed")
        task_count_before = len(storage.get_tasks())
        execution_id = self.create_execution("qa_engineer", status="completed")
        execution_count_before = len(storage.get_executions(limit=100))

        overview = dashboard.get_dashboard_overview()

        self.assertEqual(overview["tasks"], {
            "total": 4, "pending": 1, "in_progress": 1,
            "completed": 1, "failed": 1, "cancelled": 0,
            "needs_human": 0, "needs_human_task_ids": [],
        })
        self.assertEqual(overview["agents"]["total"], 3)
        self.assertEqual(overview["agents"]["currently_executing"], 0)
        self.assertEqual(overview["recent_executions"][0]["id"], execution_id)
        self.assertEqual(len(storage.get_tasks()), task_count_before)
        self.assertEqual(len(storage.get_executions(limit=100)), execution_count_before)

    def test_agent_status_is_derived_and_current_task_is_linked(self):
        task_id = self.create_task("Active Task", "in_progress")
        self.create_execution("software_engineer", task_id, status="running")

        agents = {agent["agent_id"]: agent for agent in dashboard.get_dashboard_agents()}
        software_engineer = agents["software_engineer"]

        self.assertEqual(software_engineer["persisted_status"], "registered")
        self.assertEqual(software_engineer["current_status"], "executing")
        self.assertIn("derived", software_engineer["current_status_source"])
        self.assertEqual(software_engineer["current_task"]["id"], task_id)
        self.assertEqual(agents["qa_engineer"]["current_status"], "idle")
        self.assertIsNone(agents["qa_engineer"]["last_execution_status"])

    def test_activity_order_pagination_and_safe_fields(self):
        task_id = self.create_task("Linked activity")
        start = datetime.now(timezone.utc) - timedelta(minutes=2)
        ids = []
        for index in range(3):
            started = (start + timedelta(seconds=index * 10)).isoformat()
            finished = (start + timedelta(seconds=index * 10 + 2)).isoformat()
            ids.append(self.create_execution(
                "software_engineer", task_id, "completed", started, finished
            ))

        first_page = dashboard.get_dashboard_activity(limit=2, offset=0)
        second_page = dashboard.get_dashboard_activity(limit=2, offset=2)

        self.assertEqual([item["id"] for item in first_page["items"]], [ids[2], ids[1]])
        self.assertTrue(first_page["has_more"])
        self.assertEqual([item["id"] for item in second_page["items"]], [ids[0]])
        self.assertFalse(second_page["has_more"])
        item = first_page["items"][0]
        self.assertEqual(item["task_id"], task_id)
        self.assertEqual(item["agent_id"], "software_engineer")
        self.assertEqual(item["duration_seconds"], 2.0)
        self.assertNotIn("input", item)
        self.assertNotIn("output", item)
        self.assertNotIn("error", item)
        self.assertIsNone(item["sandbox_tests"])

    def test_overview_counts_tasks_that_need_human_review(self):
        self.create_task("Fine", "completed")
        flagged = self.create_task("Broken code", "completed")
        storage.set_task_needs_human(flagged, "Os testes pytest do código final continuam falhando.")

        tasks = dashboard.get_dashboard_overview()["tasks"]
        self.assertEqual(tasks["needs_human"], 1)
        self.assertEqual(tasks["needs_human_task_ids"], [flagged])
        self.assertEqual(tasks["completed"], 2)

    def test_activity_shows_pytest_status_and_summary_but_not_output(self):
        task_id = self.create_task("Tested code")
        execution_id = self.create_execution("software_engineer", task_id)
        storage.save_execution_sandbox_result(
            execution_id, "failed", "1 failed, 2 passed", "E   assert -1 == 5")

        item = dashboard.get_dashboard_activity(limit=5)["items"][0]
        self.assertEqual(item["sandbox_tests"],
                         {"status": "failed", "summary": "1 failed, 2 passed"})
        monitoring = dashboard.get_dashboard_monitoring(limit=5)
        self.assertEqual(monitoring["activity"]["items"][0]["sandbox_tests"]["status"], "failed")
        self.assertNotIn("assert", str(monitoring))

    def test_monitoring_snapshot_tracks_active_task_and_execution(self):
        task_id = self.create_task("Live task", "in_progress")
        execution_id = self.create_execution("software_engineer", task_id, status="running")

        snapshot = dashboard.get_dashboard_monitoring(limit=8, offset=0)

        agent = next(item for item in snapshot["agents"] if item["agent_id"] == "software_engineer")
        self.assertEqual(agent["current_status"], "executing")
        self.assertEqual(agent["current_task"]["id"], task_id)
        self.assertEqual(snapshot["activity"]["items"][0]["id"], execution_id)
        self.assertEqual(snapshot["activity"]["items"][0]["task_id"], task_id)
        self.assertEqual(snapshot["overview"]["tasks"]["in_progress"], 1)
        serialized = str(snapshot)
        self.assertNotIn("private input", serialized)
        self.assertNotIn("private output", serialized)
        self.assertNotIn("private error", serialized)

    def test_empty_database_and_unavailable_timestamps(self):
        overview = dashboard.get_dashboard_overview()
        self.assertEqual(overview["tasks"]["total"], 0)
        self.assertEqual(overview["recent_executions"], [])
        self.assertEqual(dashboard.get_dashboard_activity()["items"], [])
        self.assertTrue(all(
            agent["current_status"] == "idle"
            and agent["last_execution"] is None
            for agent in dashboard.get_dashboard_agents()
        ))

        execution_id = storage.create_execution(
            None, "qa_engineer", "input", "invalid timestamp"
        )
        item = dashboard.get_dashboard_activity()["items"][0]
        self.assertEqual(item["id"], execution_id)
        self.assertIsNone(item["duration_seconds"])
        self.assertIsNone(item["task_id"])


if __name__ == "__main__":
    unittest.main()
