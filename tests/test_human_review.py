import importlib
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    openai_stub = types.ModuleType("openai")
    openai_stub.OpenAI = object
    sys.modules["openai"] = openai_stub

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import orchestrator
from app.memory import storage

REASON = "Os testes pytest do código final continuam falhando."


class HumanReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        # routes initializes the database on import: only import it with a temp DB.
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def flagged_task(self, status="completed"):
        now = datetime.now(timezone.utc).isoformat()
        task_id = storage.create_task("Funcao soma", "Implementar soma", now)
        if status != "pending":
            storage.update_task_status(task_id, status, now)
        storage.set_task_needs_human(task_id, REASON)
        return task_id

    def review(self, task_id, action, note=None):
        body = {"action": action}
        if note is not None:
            body["note"] = note
        return self.client.post(f"/tasks/{task_id}/review", json=body)

    def test_approve_clears_flag_keeps_completed_and_records_review(self):
        task_id = self.flagged_task()
        with patch.object(orchestrator.logger, "warning") as warning:
            response = self.review(task_id, "approve", "  revisei, soma ok  ")

        self.assertEqual(response.status_code, 200)
        task = response.json()
        self.assertEqual(task["status"], "completed")
        self.assertIsNone(task["needs_human_reason"])
        self.assertEqual(task["human_review"], "approved")
        self.assertEqual(task["human_review_note"], "revisei, soma ok")
        self.assertTrue(task["human_reviewed_at"])
        warning.assert_any_call(
            "human_review task_id=%s action=%s previous_reason=%s",
            task_id, "approve", REASON,
        )

    def test_reopen_moves_task_to_pending_and_it_can_be_orchestrated_again(self):
        now = datetime.now(timezone.utc).isoformat()
        task_id = storage.create_task("Implement the backend API", "Soma", now)
        with patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
             patch.object(orchestrator, "run_agent", side_effect=self.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "failed", "summary": "1 failed"}):
            first = orchestrator.orchestrate_task(task_id)
        self.assertEqual(first["decision"]["decision"], "NEEDS_HUMAN")

        response = self.review(task_id, "reopen")

        self.assertEqual(response.status_code, 200)
        task = response.json()
        self.assertEqual(task["status"], "pending")
        self.assertIsNone(task["needs_human_reason"])
        self.assertEqual(task["human_review"], "reopened")
        self.assertIsNone(task["human_review_note"])

        with patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
             patch.object(orchestrator, "run_agent", side_effect=self.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "passed", "summary": "3 passed"}):
            result = orchestrator.orchestrate_task(task_id)
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("decision", result)
        self.assertEqual(len(storage.get_task_plan_revisions(task_id)), 2)

    @staticmethod
    def fake_agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
        return {"agent_id": agent_id, "agent_name": agent_id, "provider": "mock",
                "model": "mock", "status": "completed", "response": f"out {agent_id}"}

    def test_review_rejects_unflagged_in_progress_and_missing_tasks(self):
        now = datetime.now(timezone.utc).isoformat()
        plain = storage.create_task("Sem marca", "Nada a revisar", now)
        running = self.flagged_task(status="in_progress")

        for task_id in (plain, running):
            with self.subTest(task_id=task_id):
                response = self.review(task_id, "approve")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "task_not_flagged")
        self.assertEqual(storage.get_task(running)["needs_human_reason"], REASON)
        self.assertEqual(self.review(999999, "approve").status_code, 404)

    def test_review_validates_action_and_note_length(self):
        task_id = self.flagged_task()
        self.assertEqual(self.review(task_id, "delete").status_code, 422)
        self.assertEqual(self.review(task_id, "approve", "x" * 501).status_code, 422)
        self.assertEqual(storage.get_task(task_id)["needs_human_reason"], REASON)

    def test_second_review_is_rejected_after_flag_is_cleared(self):
        task_id = self.flagged_task()
        self.assertEqual(self.review(task_id, "approve").status_code, 200)
        self.assertEqual(self.review(task_id, "reopen").status_code, 409)
        self.assertEqual(storage.get_task(task_id)["status"], "completed")

    def test_orchestration_without_pytest_failure_clears_stale_flag(self):
        task_id = self.flagged_task(status="pending")
        with patch.object(orchestrator, "run_agent", side_effect=self.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None):
            orchestrator.orchestrate_task(task_id)
        self.assertIsNone(storage.get_task(task_id)["needs_human_reason"])


def _leave_queue(task_id):
    with orchestrator._queue:
        if task_id in orchestrator._waiting:
            orchestrator._waiting.remove(task_id)


class BackgroundOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        now = datetime.now(timezone.utc).isoformat()
        self.task_id = storage.create_task("Implement the backend API", "Soma", now)

    def tearDown(self):
        _leave_queue(self.task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def post(self, query="?background=true"):
        return self.client.post(f"/tasks/{self.task_id}/orchestrate{query}")

    def test_background_answers_202_and_runs_after_the_response(self):
        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "failed", "summary": "1 failed"}), \
             patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = self.post()

        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertEqual((body["id"], body["status"], body["orchestration"]),
                         (self.task_id, "pending", "queued"))
        # TestClient waits for background tasks: the run has finished here.
        self.assertEqual(storage.get_task(self.task_id)["status"], "completed")
        self.assertEqual(orchestrator.queue_positions(), {})
        warning.assert_any_call(
            "orchestration_background task_id=%s result=%s decision=%s code=%s",
            self.task_id, "completed", "NEEDS_HUMAN", "SANDBOX_TESTS_FAILED",
        )

    def test_background_failure_is_logged_and_task_fails(self):
        def broken_agent(*args, **kwargs):
            raise RuntimeError("boom")

        with patch.object(orchestrator, "run_agent", side_effect=broken_agent), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = self.post()

        self.assertEqual(response.status_code, 202)
        self.assertEqual(storage.get_task(self.task_id)["status"], "failed")
        self.assertEqual(orchestrator.queue_positions(), {})
        logged = [c for c in warning.call_args_list
                  if c.args and c.args[0].startswith("orchestration_background")]
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0].args[1:3], (self.task_id, "failed"))

    def test_rejects_missing_not_pending_and_already_queued(self):
        self.assertEqual(self.client.post("/tasks/999999/orchestrate?background=true")
                         .status_code, 404)

        orchestrator.queue_orchestration(self.task_id)
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "task_not_eligible")
        self.assertEqual(response.json()["detail"]["status"], "queued")

        _leave_queue(self.task_id)
        storage.update_task_status(self.task_id, "completed",
                                   datetime.now(timezone.utc).isoformat())
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["status"], "completed")

    def test_without_background_the_route_stays_synchronous(self):
        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None):
            response = self.post(query="")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "completed")
        self.assertNotIn("orchestration", response.json())


class OrchestrationQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        now = datetime.now(timezone.utc).isoformat()
        self.first = storage.create_task("Implement the backend API", "Primeira", now)
        self.second = storage.create_task("Implement the backend API", "Segunda", now)

    def tearDown(self):
        for task_id in (self.first, self.second):
            _leave_queue(task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_runs_one_at_a_time_in_arrival_order_and_shows_position(self):
        release = threading.Event()
        started = threading.Event()
        order = []
        active = []
        overlap = []

        def slow_agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            active.append(task_id)
            overlap.append(len(set(active)))
            if task_id == self.first:
                started.set()
                release.wait(10)
            order.append(task_id)
            active.remove(task_id)
            return HumanReviewTests.fake_agent(agent_id, task)

        with patch.object(orchestrator, "run_agent", side_effect=slow_agent),              patch.object(orchestrator, "_save_and_test_code", return_value=None),              patch.object(orchestrator.logger, "warning") as warning:
            first = threading.Thread(target=orchestrator.orchestrate_task, args=(self.first,))
            first.start()
            self.assertTrue(started.wait(5))
            queued = orchestrator.queue_orchestration(self.second)
            self.assertEqual(queued["queue_position"], 1)
            second = threading.Thread(target=orchestrator.run_queued_orchestration,
                                      args=(self.second,))
            second.start()

            tasks = {task["id"]: task for task in self.client.get("/tasks").json()}
            self.assertEqual(tasks[self.second]["queue_position"], 1)
            self.assertNotIn("queue_position", tasks[self.first])
            self.assertEqual(self.client.get(f"/tasks/{self.second}").json()["queue_position"], 1)
            again = self.client.post(f"/tasks/{self.second}/orchestrate?background=true")
            self.assertEqual(again.status_code, 409)
            self.assertEqual(again.json()["detail"]["status"], "queued")
            self.assertEqual(storage.get_task(self.second)["status"], "pending")

            release.set()
            first.join(10)
            second.join(10)

        self.assertEqual(max(overlap), 1)
        self.assertEqual(order[0], self.first)
        self.assertEqual(order[-1], self.second)
        self.assertEqual(storage.get_task(self.second)["status"], "completed")
        self.assertEqual(orchestrator.queue_positions(), {})
        warning.assert_any_call("orchestration_queued task_id=%s position=%s", self.second, 1)

    def test_failure_hands_the_turn_to_the_next_task(self):
        def broken_agent(*args, **kwargs):
            raise RuntimeError("boom")

        with patch.object(orchestrator, "run_agent", side_effect=broken_agent):
            with self.assertRaises(Exception):
                orchestrator.orchestrate_task(self.first)
        self.assertIsNone(orchestrator._running[0])
        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent),              patch.object(orchestrator, "_save_and_test_code", return_value=None):
            self.assertEqual(orchestrator.orchestrate_task(self.second)["status"], "completed")
        self.assertEqual(storage.get_task(self.first)["status"], "failed")


class PersistentQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        self.now = datetime.now(timezone.utc).isoformat()
        self.created = []

    def tearDown(self):
        for task_id in self.created:
            _leave_queue(task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def task(self, description, status="pending", queued_at=None):
        task_id = storage.create_task("Implement the backend API", description, self.now)
        self.created.append(task_id)
        if status != "pending":
            storage.update_task_status(task_id, status, self.now)
        if queued_at:
            storage.set_task_queued(task_id, queued_at)
        return task_id

    def test_queue_mark_is_saved_and_cleared_when_the_run_starts(self):
        task_id = self.task("Soma")
        orchestrator.queue_orchestration(task_id)
        self.assertTrue(storage.get_task(task_id)["queued_at"])
        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None):
            orchestrator.run_queued_orchestration(task_id)
        task = storage.get_task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertIsNone(task["queued_at"])

    def test_cancel_clears_queue_mark(self):
        task_id = self.task("Soma", queued_at=self.now)
        storage.cancel_task(task_id, None, self.now)
        self.assertIsNone(storage.get_task(task_id)["queued_at"])

    def test_startup_resumes_queued_tasks_in_order_and_clears_stale_marks(self):
        later = self.task("Depois", queued_at="2026-12-07T10:00:02+00:00")
        earlier = self.task("Antes", queued_at="2026-12-07T10:00:01+00:00")
        stale = self.task("Ja feita", status="completed", queued_at="2026-12-07T10:00:00+00:00")
        never = self.task("Nunca enfileirada")
        order = []

        def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            if agent_id == "software_engineer":
                order.append(task_id)
            return HumanReviewTests.fake_agent(agent_id, task)

        with patch.object(orchestrator, "run_agent", side_effect=agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None), \
             patch.object(orchestrator.logger, "warning") as warning:
            threads = orchestrator.resume_queued_orchestrations()
            for thread in threads:
                thread.join(10)

        self.assertEqual(order, [earlier, later])
        for task_id in (earlier, later):
            task = storage.get_task(task_id)
            self.assertEqual((task["status"], task["queued_at"]), ("completed", None))
        self.assertIsNone(storage.get_task(stale)["queued_at"])
        self.assertEqual(storage.get_task(never)["status"], "pending")
        warning.assert_any_call("orchestration_resumed task_ids=%s", f"{earlier},{later}")

    def test_startup_with_empty_queue_does_nothing(self):
        self.task("Nada")
        with patch.object(orchestrator.logger, "warning") as warning:
            self.assertEqual(orchestrator.resume_queued_orchestrations(), [])
        warning.assert_not_called()

    def test_app_startup_resumes_after_recovery(self):
        main = importlib.import_module("app.main")
        calls = []
        with patch.object(main, "recover_interrupted_tasks",
                          side_effect=lambda: calls.append("recover")), \
             patch.object(main, "resume_queued_orchestrations",
                          side_effect=lambda: calls.append("resume")):
            with TestClient(main.app):
                pass
        self.assertEqual(calls, ["recover", "resume"])


class CancelTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.now = datetime.now(timezone.utc).isoformat()

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def task(self, status="pending"):
        task_id = storage.create_task("string", "string", self.now)
        if status == "cancelled":
            storage.cancel_task(task_id, None, self.now)
        elif status != "pending":
            storage.update_task_status(task_id, status, self.now)
        return task_id

    def test_cancel_pending_and_failed_keeps_history_and_logs(self):
        for status in ("pending", "failed"):
            with self.subTest(status=status):
                task_id = self.task(status)
                with patch.object(orchestrator.logger, "warning") as warning:
                    response = self.client.post(f"/tasks/{task_id}/cancel",
                                                json={"note": "  tarefa de teste  "})
                self.assertEqual(response.status_code, 200)
                task = response.json()
                self.assertEqual(task["status"], "cancelled")
                self.assertEqual(task["human_review"], "cancelled")
                self.assertEqual(task["human_review_note"], "tarefa de teste")
                self.assertTrue(task["human_reviewed_at"])
                self.assertEqual(storage.get_task(task_id)["title"], "string")
                warning.assert_any_call("task_cancelled task_id=%s previous_status=%s",
                                        task_id, status)

    def test_cancel_without_body_works(self):
        task_id = self.task()
        response = self.client.post(f"/tasks/{task_id}/cancel")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["human_review_note"])

    def test_cancel_rejects_other_statuses_missing_task_and_long_note(self):
        for status in ("completed", "in_progress", "cancelled"):
            with self.subTest(status=status):
                task_id = self.task(status)
                response = self.client.post(f"/tasks/{task_id}/cancel")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "task_not_cancellable")
                self.assertEqual(response.json()["detail"]["status"], status)
                self.assertEqual(storage.get_task(task_id)["status"], status)
        self.assertEqual(self.client.post("/tasks/999999/cancel").status_code, 404)
        task_id = self.task()
        self.assertEqual(self.client.post(f"/tasks/{task_id}/cancel",
                                          json={"note": "x" * 501}).status_code, 422)
        self.assertEqual(storage.get_task(task_id)["status"], "pending")

    def test_cancelled_task_is_not_orchestrated_but_can_be_restored(self):
        task_id = self.task()
        self.client.post(f"/tasks/{task_id}/cancel")
        for query in ("", "?background=true"):
            with self.subTest(query=query):
                response = self.client.post(f"/tasks/{task_id}/orchestrate{query}")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "task_not_eligible")
        self.assertEqual(storage.get_task_plan_revisions(task_id), [])

        response = self.client.patch(f"/tasks/{task_id}/status", json={"status": "pending"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "pending")

    def test_overview_counts_cancelled(self):
        from app.core.dashboard import get_dashboard_overview

        self.client.post(f"/tasks/{self.task()}/cancel")
        self.task()
        tasks = get_dashboard_overview()["tasks"]
        self.assertEqual((tasks["total"], tasks["pending"], tasks["cancelled"]), (2, 1, 1))


class InterruptedOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_startup_fails_stuck_task_plan_and_running_execution(self):
        now = datetime.now(timezone.utc).isoformat()
        stuck = storage.create_task("Implement the backend API", "Stuck", now)
        done = storage.create_task("Implement the backend API", "Done", now)
        storage.update_task_status(done, "completed", now)
        storage.save_task_plan(stuck, "Objetivo", [{"agent_id": "software_engineer"}],
                               ["software_engineer"], "Plano", now)
        storage.claim_task_and_start_plan(stuck, now)
        plan_id = storage.get_task_plan(stuck)["plan_id"]
        running = storage.create_execution(stuck, "software_engineer", "in", now,
                                           plan_id=plan_id)

        with patch.object(orchestrator.logger, "warning") as warning:
            recovered = orchestrator.recover_interrupted_tasks()

        self.assertEqual(recovered, [stuck])
        self.assertEqual(storage.get_task(stuck)["status"], "failed")
        self.assertEqual(storage.get_task(done)["status"], "completed")
        self.assertEqual(storage.get_task_plan(stuck)["status"], "failed")
        revision = storage.get_task_plan_revisions(stuck)[-1]
        self.assertEqual(revision["failure_code"], "ORCHESTRATION_INTERRUPTED")
        execution = storage.get_execution(running)
        self.assertEqual((execution["status"], execution["failure_code"]),
                         ("failed", "ORCHESTRATION_INTERRUPTED"))
        warning.assert_any_call(
            "orchestration_interrupted task_ids=%s decision=%s reason=%s",
            str(stuck), "RETRY_ELIGIBLE",
            "A orquestração foi interrompida por reinício; pode ser refeita.",
        )

        # The task is no longer locked: it can be reset and orchestrated again.
        self.assertTrue(storage.update_task_status_manually(stuck, "pending", now))
        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None):
            self.assertEqual(orchestrator.orchestrate_task(stuck)["status"], "completed")

    def test_startup_with_nothing_stuck_does_nothing(self):
        with patch.object(orchestrator.logger, "warning") as warning:
            self.assertEqual(orchestrator.recover_interrupted_tasks(), [])
        warning.assert_not_called()


class RetryTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.now = datetime.now(timezone.utc).isoformat()
        self.task_id = storage.create_task("Implement the backend API", "Soma", self.now)

    def tearDown(self):
        _leave_queue(self.task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_retry_failed_task_queues_and_runs_again_keeping_history(self):
        def broken_agent(*args, **kwargs):
            raise RuntimeError("boom")

        with patch.object(orchestrator, "run_agent", side_effect=broken_agent):
            self.client.post(f"/tasks/{self.task_id}/orchestrate?background=true")
        self.assertEqual(storage.get_task(self.task_id)["status"], "failed")
        plans_before = len(storage.get_task_plan_revisions(self.task_id))

        with patch.object(orchestrator, "run_agent", side_effect=HumanReviewTests.fake_agent), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "passed", "summary": "1 passed"}), \
             patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = self.client.post(f"/tasks/{self.task_id}/retry")

        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertEqual((body["status"], body["orchestration"], body["queue_position"]),
                         ("pending", "queued", 1))
        self.assertEqual(storage.get_task(self.task_id)["status"], "completed")
        self.assertGreater(len(storage.get_task_plan_revisions(self.task_id)), plans_before)
        self.assertEqual(orchestrator.queue_positions(), {})
        warning.assert_any_call("task_retry task_id=%s", self.task_id)

    def test_retry_rejects_other_statuses_flagged_and_missing(self):
        for status in ("pending", "completed", "in_progress"):
            with self.subTest(status=status):
                task_id = storage.create_task("x", "y", self.now)
                if status != "pending":
                    storage.update_task_status(task_id, status, self.now)
                response = self.client.post(f"/tasks/{task_id}/retry")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "task_not_retryable")
                self.assertEqual(response.json()["detail"]["status"], status)
                self.assertEqual(storage.get_task(task_id)["status"], status)

        storage.update_task_status(self.task_id, "failed", self.now)
        storage.set_task_needs_human(self.task_id, "SANDBOX_TESTS_FAILED")
        response = self.client.post(f"/tasks/{self.task_id}/retry")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["status"], "needs_human")
        self.assertEqual(storage.get_task(self.task_id)["status"], "failed")
        self.assertEqual(self.client.post("/tasks/999999/retry").status_code, 404)


class TaskProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.now = datetime.now(timezone.utc).isoformat()

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def running_task(self, agent="software_engineer"):
        task_id = storage.create_task("Implement the backend API", "Soma", self.now)
        order = ["solution_designer", "software_engineer", "qa_engineer"]
        storage.save_task_plan(task_id, "Objetivo", [{"agent_id": a} for a in order],
                               order, "Plano", self.now)
        storage.claim_task_and_start_plan(task_id, self.now)
        plan_id = storage.get_task_plan(task_id)["plan_id"]
        storage.create_execution(task_id, "solution_designer", "in", self.now, plan_id=plan_id)
        storage.create_execution(task_id, agent, "in", self.now, plan_id=plan_id)
        return task_id

    def test_in_progress_task_shows_current_agent_step_and_start(self):
        task_id = self.running_task()
        expected = {"phase": "agent", "agent_id": "software_engineer", "started_at": self.now,
                    "step": 2, "total_steps": 3}
        self.assertEqual(self.client.get(f"/tasks/{task_id}").json()["progress"], expected)
        listed = {t["id"]: t for t in self.client.get("/tasks").json()}
        self.assertEqual(listed[task_id]["progress"], expected)

    def test_progress_absent_for_other_tasks_and_stale_running_rows(self):
        stale = self.running_task()
        storage.update_task_status(stale, "failed", self.now)
        pending = storage.create_task("Outra", "Nada", self.now)
        for task_id in (stale, pending):
            self.assertNotIn("progress", self.client.get(f"/tasks/{task_id}").json())
        self.assertTrue(all("progress" not in t for t in self.client.get("/tasks").json()))

    def test_pytest_phase_shows_while_waiting_for_the_sandbox(self):
        task_id = self.running_task()
        with storage.get_connection() as connection:
            connection.execute("UPDATE agent_executions SET status = 'completed' WHERE task_id = ?",
                               (task_id,))
            connection.commit()
        seen = {}

        def fake_sandbox(sandbox_task_id, code_path):
            seen["phases"] = orchestrator.pytest_phases()
            seen["api"] = self.client.get(f"/tasks/{task_id}").json().get("progress")
            seen["list"] = {t["id"]: t for t in self.client.get("/tasks").json()}[task_id].get("progress")
            return {"status": "passed", "summary": "1 passed"}

        with patch.object(orchestrator, "save_engineer_code", return_value="engenheiro.py"),              patch.object(orchestrator, "run_sandbox_tests", side_effect=fake_sandbox):
            result = orchestrator._save_and_test_code(task_id, "codigo")

        self.assertEqual(result["status"], "passed")
        self.assertIn(task_id, seen["phases"])
        for progress in (seen["api"], seen["list"]):
            self.assertEqual(progress, {"phase": "pytest", "agent_id": None,
                                        "started_at": seen["phases"][task_id],
                                        "step": None, "total_steps": None})
        self.assertEqual(orchestrator.pytest_phases(), {})
        self.assertNotIn("progress", self.client.get(f"/tasks/{task_id}").json())

    def test_pytest_phase_is_cleared_on_error(self):
        with patch.object(orchestrator, "save_engineer_code", return_value="engenheiro.py"),              patch.object(orchestrator, "run_sandbox_tests", side_effect=RuntimeError("boom")):
            self.assertIsNone(orchestrator._save_and_test_code(5, "codigo"))
        self.assertEqual(orchestrator.pytest_phases(), {})

    def test_agent_outside_plan_has_no_step(self):
        task_id = self.running_task(agent="extra_agent")
        progress = self.client.get(f"/tasks/{task_id}").json()["progress"]
        self.assertEqual((progress["agent_id"], progress["step"], progress["total_steps"]),
                         ("extra_agent", None, 3))


class EditTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        self.now = "2026-01-01T00:00:00+00:00"

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def task(self, status="pending"):
        task_id = storage.create_task("string", "string", self.now)
        if status == "cancelled":
            storage.cancel_task(task_id, None, self.now)
        elif status != "pending":
            storage.update_task_status(task_id, status, self.now)
        return task_id

    def test_edit_pending_and_failed_updates_text_and_logs(self):
        for status in ("pending", "failed"):
            with self.subTest(status=status):
                task_id = self.task(status)
                with patch.object(orchestrator.logger, "warning") as warning:
                    response = self.client.patch(f"/tasks/{task_id}", json={
                        "title": "  Funcao soma  ", "description": "Implementar soma(a, b)"})
                self.assertEqual(response.status_code, 200)
                task = response.json()
                self.assertEqual((task["title"], task["description"], task["status"]),
                                 ("Funcao soma", "Implementar soma(a, b)", status))
                self.assertNotEqual(task["updated_at"], self.now)
                warning.assert_any_call("task_edited task_id=%s fields=%s",
                                        task_id, "title,description")

    def test_edit_only_one_field_keeps_the_other(self):
        task_id = self.task()
        response = self.client.patch(f"/tasks/{task_id}", json={"description": "Nova descricao"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["title"], response.json()["description"]),
                         ("string", "Nova descricao"))

    def test_edit_validation(self):
        task_id = self.task()
        for body in ({}, {"title": "  ab  "}, {"title": "x" * 201},
                     {"description": "x" * 5001}, {"title": None, "description": None}):
            with self.subTest(body=body):
                self.assertEqual(self.client.patch(f"/tasks/{task_id}", json=body).status_code, 422)
        self.assertEqual(storage.get_task(task_id)["title"], "string")

    def test_edit_rejects_other_statuses_and_missing(self):
        for status in ("in_progress", "completed", "cancelled"):
            with self.subTest(status=status):
                task_id = self.task(status)
                response = self.client.patch(f"/tasks/{task_id}", json={"title": "Novo titulo"})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "task_not_editable")
                self.assertEqual(response.json()["detail"]["status"], status)
                self.assertEqual(storage.get_task(task_id)["title"], "string")
        self.assertEqual(self.client.patch("/tasks/999999", json={"title": "Novo"}).status_code, 404)

    def test_queued_task_can_be_edited_and_keeps_its_place(self):
        task_id = self.task()
        orchestrator.queue_orchestration(task_id)
        try:
            response = self.client.patch(f"/tasks/{task_id}", json={"title": "Novo titulo"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["queue_position"], 1)
        finally:
            _leave_queue(task_id)


class CancelQueuedTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)
        now = datetime.now(timezone.utc).isoformat()
        self.running, self.cancelled, self.last = (
            storage.create_task("Implement the backend API", name, now)
            for name in ("Rodando", "Cancelada", "Ultima"))

    def tearDown(self):
        for task_id in (self.running, self.cancelled, self.last):
            _leave_queue(task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_cancel_takes_task_out_of_queue_and_queue_keeps_moving(self):
        release = threading.Event()
        started = threading.Event()
        ran = []

        def slow_agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            if task_id == self.running:
                started.set()
                release.wait(10)
            ran.append(task_id)
            return HumanReviewTests.fake_agent(agent_id, task)

        with patch.object(orchestrator, "run_agent", side_effect=slow_agent), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None), \
             patch.object(orchestrator.logger, "warning") as warning:
            first = threading.Thread(target=orchestrator.orchestrate_task, args=(self.running,))
            first.start()
            self.assertTrue(started.wait(5))
            waiting = []
            for task_id in (self.cancelled, self.last):
                orchestrator.queue_orchestration(task_id)
                thread = threading.Thread(target=orchestrator.run_queued_orchestration,
                                          args=(task_id,))
                thread.start()
                waiting.append(thread)
            self.assertEqual(orchestrator.queue_positions(), {self.cancelled: 1, self.last: 2})

            response = self.client.post(f"/tasks/{self.cancelled}/cancel")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("queue_position", response.json())
            waiting[0].join(5)
            self.assertFalse(waiting[0].is_alive())
            self.assertEqual(orchestrator.queue_positions(), {self.last: 1})
            tasks = {task["id"]: task for task in self.client.get("/tasks").json()}
            self.assertNotIn("queue_position", tasks[self.cancelled])
            self.assertEqual(tasks[self.last]["queue_position"], 1)

            release.set()
            first.join(10)
            waiting[1].join(10)

        self.assertEqual(storage.get_task(self.cancelled)["status"], "cancelled")
        self.assertEqual(storage.get_task(self.last)["status"], "completed")
        self.assertNotIn(self.cancelled, ran)
        self.assertIn(self.last, ran)
        warning.assert_any_call("orchestration_skipped task_id=%s reason=left_queue",
                                self.cancelled)
        background = [c.args[1] for c in warning.call_args_list
                      if c.args and c.args[0].startswith("orchestration_background")]
        self.assertEqual(background, [self.last])
        self.assertEqual(orchestrator.queue_positions(), {})

    def test_sync_caller_waiting_in_queue_gets_409_when_cancelled(self):
        orchestrator._running[0] = -1  # someone else is running
        try:
            result = {}

            def call():
                try:
                    orchestrator.orchestrate_task(self.cancelled)
                except orchestrator.TaskNotEligibleError as error:
                    result["status"] = error.status

            thread = threading.Thread(target=call)
            thread.start()
            for _ in range(50):
                if orchestrator.queue_positions():
                    break
                threading.Event().wait(0.05)
            self.client.post(f"/tasks/{self.cancelled}/cancel")
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, {"status": "left_queue"})
        finally:
            with orchestrator._queue:
                orchestrator._running[0] = None
                orchestrator._queue.notify_all()


class QueueWaitsForAiTests(unittest.TestCase):
    """S6-18: a queued task holds its turn while Ollama is down instead of failing."""

    def setUp(self):
        from app.core import orchestrator
        self.orchestrator = orchestrator
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        self.routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(self.routes.router)
        self.client = TestClient(app)
        now = datetime.now(timezone.utc).isoformat()
        self.first = storage.create_task("Implement the backend API", "Primeira", now)
        self.second = storage.create_task("Implement the backend API", "Segunda", now)
        self.health = {"status": "offline"}
        self.patches = [
            patch.object(orchestrator, "check_ai_provider",
                         side_effect=lambda force=False, model=None: {"provider": "ollama", "model": "m",
                                                          "message": "", **self.health}),
            patch.object(orchestrator, "AI_RECHECK_SECONDS", 0.05),
            patch.object(orchestrator, "_save_and_test_code", return_value=None),
            patch.dict("os.environ", {"AI_PROVIDER": "mock"}),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        with self.orchestrator._queue:
            for task_id in (self.first, self.second):
                if task_id in self.orchestrator._waiting:
                    self.orchestrator._waiting.remove(task_id)
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def start(self, task_id):
        self.orchestrator.queue_orchestration(task_id)
        thread = threading.Thread(target=self.orchestrator.run_queued_orchestration,
                                  args=(task_id,), daemon=True)
        thread.start()
        return thread

    def wait_until(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def test_waits_while_offline_then_runs_in_order_when_back(self):
        ran = []

        def agent(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            ran.append(task_id)
            return HumanReviewTests.fake_agent(agent_id, task)

        with patch.object(self.orchestrator, "run_agent", side_effect=agent), \
             patch.object(self.orchestrator.logger, "warning") as warning:
            threads = [self.start(self.first), self.start(self.second)]
            self.assertTrue(self.wait_until(lambda: self.first in self.orchestrator.ai_waits()))
            time.sleep(0.2)
            self.assertEqual(ran, [])
            first = self.client.get(f"/tasks/{self.first}").json()
            self.assertEqual((first["status"], first["waiting_for_ai"]["status"]),
                             ("pending", "offline"))
            self.assertTrue(first["waiting_for_ai"]["since"])
            self.assertTrue(storage.get_task(self.first)["queued_at"])
            listed = {t["id"]: t for t in self.client.get("/tasks").json()}
            self.assertIn("waiting_for_ai", listed[self.first])
            self.assertEqual(listed[self.second]["queue_position"], 1)
            self.assertNotIn("waiting_for_ai", listed[self.second])

            self.health = {"status": "ready"}
            for thread in threads:
                thread.join(5)

        self.assertEqual(storage.get_task(self.first)["status"], "completed")
        self.assertEqual(storage.get_task(self.second)["status"], "completed")
        self.assertLess(ran.index(self.first), ran.index(self.second))
        self.assertEqual(self.orchestrator.ai_waits(), {})
        messages = [c.args[0] for c in warning.call_args_list if c.args]
        self.assertEqual(messages.count("orchestration_waiting_ai task_id=%s status=%s"), 1)
        warning.assert_any_call("orchestration_waiting_ai task_id=%s status=%s",
                                self.first, "offline")
        self.assertTrue(any(c.args[:2] == ("orchestration_ai_back task_id=%s waited_seconds=%s",
                                           self.first) for c in warning.call_args_list))

    def test_cancel_while_waiting_frees_the_turn_for_the_next_task(self):
        with patch.object(self.orchestrator, "AI_RECHECK_SECONDS", 30), \
             patch.object(self.orchestrator, "run_agent",
                          side_effect=HumanReviewTests.fake_agent), \
             patch.object(self.orchestrator.logger, "warning") as warning:
            threads = [self.start(self.first), self.start(self.second)]
            self.assertTrue(self.wait_until(lambda: self.first in self.orchestrator.ai_waits()))
            self.health = {"status": "ready"}
            started = time.monotonic()
            response = self.client.post(f"/tasks/{self.first}/cancel")
            self.assertEqual(response.status_code, 200)
            for thread in threads:
                thread.join(5)
            self.assertLess(time.monotonic() - started, 5)

        self.assertEqual(storage.get_task(self.first)["status"], "cancelled")
        self.assertEqual(storage.get_task(self.second)["status"], "completed")
        warning.assert_any_call("orchestration_skipped task_id=%s reason=left_queue", self.first)
        self.assertEqual(self.orchestrator.ai_waits(), {})

    def test_ready_provider_does_not_wait_or_log(self):
        self.health = {"status": "ready"}
        with patch.object(self.orchestrator, "run_agent",
                          side_effect=HumanReviewTests.fake_agent), \
             patch.object(self.orchestrator.logger, "warning") as warning:
            self.start(self.first).join(5)
        self.assertEqual(storage.get_task(self.first)["status"], "completed")
        self.assertFalse(any(c.args and "waiting_ai" in c.args[0]
                             for c in warning.call_args_list))


class RootRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        main = importlib.import_module("app.main")
        self.client = TestClient(main.app)

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_browser_is_redirected_to_dashboard(self):
        response = self.client.get("/", headers={"Accept": "text/html,*/*"},
                                   follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/dashboard-ui/")

    def test_api_client_keeps_json_status(self):
        response = self.client.get("/", headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "online")

    def test_app_startup_recovers_stuck_tasks(self):
        storage.initialize_database()
        now = datetime.now(timezone.utc).isoformat()
        stuck = storage.create_task("Analisar", "Preso", now)
        storage.update_task_status(stuck, "in_progress", now)
        main = importlib.import_module("app.main")
        with TestClient(main.app):
            pass
        self.assertEqual(storage.get_task(stuck)["status"], "failed")

    def test_dashboard_files_must_be_revalidated(self):
        for path in ("/dashboard-ui/", "/dashboard-ui/dashboard.js",
                     "/dashboard-ui/api.js", "/dashboard-ui/styles.css"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-cache")
                etag = response.headers["etag"]
                again = self.client.get(path, headers={"If-None-Match": etag})
                self.assertEqual(again.status_code, 304)
                self.assertEqual(again.headers["cache-control"], "no-cache")
                self.assertEqual(again.content, b"")

    def test_dashboard_page_has_tasks_section(self):
        page = self.client.get("/dashboard-ui/").text
        for marker in ('id="tasks"', 'id="task-form"', 'id="tasks-body"',
                       'id="task-filter"', 'value="needs_human"', 'id="tasks-next-page"',
                       'id="task-detail"', 'id="task-detail-body"', 'id="task-search"',
                       'id="quality"', 'id="quality-first-try"'):
            self.assertIn(marker, page)


if __name__ == "__main__":
    unittest.main()
