import importlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.memory import storage
from app.providers import health

OLLAMA_ENV = {"AI_PROVIDER": "ollama", "OLLAMA_URL": "http://ollama.test:11434",
              "OLLAMA_MODEL": "qwen2.5-coder:7b"}


def tags(*names):
    body = json.dumps({"models": [{"name": name} for name in names]}).encode("utf-8")
    return io.BytesIO(body)


class AiHealthCheckTests(unittest.TestCase):
    def setUp(self):
        health.clear_cache()

    def tearDown(self):
        health.clear_cache()

    def test_ready_when_model_is_installed(self):
        with patch.dict("os.environ", OLLAMA_ENV), \
             patch.object(health, "urlopen", return_value=tags("qwen2.5-coder:7b")) as call:
            result = health.check_ai_provider()
        self.assertEqual((result["provider"], result["status"], result["model"]),
                         ("ollama", "ready", "qwen2.5-coder:7b"))
        self.assertEqual(call.call_args.args[0], "http://ollama.test:11434/api/tags")
        self.assertEqual(call.call_args.kwargs["timeout"], 3)

    def test_model_without_tag_matches_latest(self):
        with patch.dict("os.environ", {**OLLAMA_ENV, "OLLAMA_MODEL": "llama3"}), \
             patch.object(health, "urlopen", return_value=tags("llama3:latest")):
            self.assertEqual(health.check_ai_provider()["status"], "ready")

    def test_model_missing(self):
        with patch.dict("os.environ", OLLAMA_ENV), \
             patch.object(health, "urlopen", return_value=tags("qwen2.5-coder:3b")):
            result = health.check_ai_provider()
        self.assertEqual(result["status"], "model_missing")
        self.assertIn("ollama pull qwen2.5-coder:7b", result["message"])

    def test_offline(self):
        with patch.dict("os.environ", OLLAMA_ENV), \
             patch.object(health, "urlopen", side_effect=OSError("refused")):
            self.assertEqual(health.check_ai_provider()["status"], "offline")

    def test_other_provider_is_not_checked(self):
        with patch.dict("os.environ", {"AI_PROVIDER": "mock"}), \
             patch.object(health, "urlopen") as call:
            self.assertEqual(health.check_ai_provider()["status"], "not_checked")
        call.assert_not_called()

    def test_result_is_cached_unless_forced(self):
        with patch.dict("os.environ", OLLAMA_ENV), \
             patch.object(health, "urlopen", side_effect=OSError("refused")) as call:
            health.check_ai_provider()
            health.check_ai_provider()
            self.assertEqual(call.call_count, 1)
            health.check_ai_provider(force=True)
            self.assertEqual(call.call_count, 2)
        with patch.dict("os.environ", OLLAMA_ENV), \
             patch.object(health, "urlopen", return_value=tags("qwen2.5-coder:7b")), \
             patch.object(health.time, "monotonic", return_value=10**9):
            self.assertEqual(health.check_ai_provider()["status"], "ready")


class AiPreflightRouteTests(unittest.TestCase):
    def setUp(self):
        health.clear_cache()
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()
        self.routes = importlib.import_module("app.api.routes")
        app = FastAPI()
        app.include_router(self.routes.router)
        self.client = TestClient(app)
        self.now = datetime.now(timezone.utc).isoformat()

    def tearDown(self):
        health.clear_cache()
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def offline(self, status="offline"):
        return patch.object(self.routes, "check_ai_provider", return_value={
            "provider": "ollama", "status": status, "model": "qwen2.5-coder:7b",
            "message": "Ollama is not responding at OLLAMA_URL."})

    def test_health_ai_endpoint(self):
        with self.offline():
            response = self.client.get("/health/ai")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "offline")

    def test_orchestrate_and_retry_answer_503_without_touching_the_task(self):
        pending = storage.create_task("Implement the backend API", "Soma", self.now)
        failed = storage.create_task("Implement the backend API", "Soma", self.now)
        storage.update_task_status(failed, "failed", self.now)
        for status in ("offline", "model_missing"):
            for path in (f"/tasks/{pending}/orchestrate?background=true",
                         f"/tasks/{pending}/orchestrate", f"/tasks/{failed}/retry"):
                with self.subTest(status=status, path=path), self.offline(status):
                    response = self.client.post(path)
                    self.assertEqual(response.status_code, 503)
                    detail = response.json()["detail"]
                    self.assertEqual((detail["code"], detail["status"]),
                                     ("ai_provider_unavailable", status))
                    self.assertTrue(detail["message"])
        self.assertEqual(storage.get_task(pending)["status"], "pending")
        self.assertIsNone(storage.get_task(pending).get("queued_at"))
        self.assertEqual(storage.get_task(failed)["status"], "failed")
        self.assertEqual(self.routes.queue_positions(), {})

    def test_mock_provider_is_not_blocked(self):
        with patch.dict("os.environ", {"AI_PROVIDER": "mock"}):
            response = self.client.post("/tasks/999999/orchestrate?background=true")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
