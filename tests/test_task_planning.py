import sys
import sqlite3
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
    OPENAI_SDK_AVAILABLE = True
except ModuleNotFoundError:
    OPENAI_SDK_AVAILABLE = False
    openai_stub = types.ModuleType("openai")
    openai_stub.OpenAI = object
    sys.modules["openai"] = openai_stub

from app.core import orchestrator
from app.core.planner import create_execution_plan
from app.memory import storage
from app.agents import runner
from app.agents.errors import (
    ConfigurationFailure,
    ExecutionFailure,
    PersistenceFailure,
    ProviderConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)
from app.providers import openai_provider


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

    def test_portuguese_screen_words_select_ui_designer(self):
        full = ["ui_ux_designer", "software_engineer", "qa_engineer"]
        self.assertEqual(
            self.agent_ids(
                "Tela de login",
                "Criar tela de login com campos usuario e senha e implementar a validacao em Python",
            ),
            full,
        )
        self.assertEqual(self.agent_ids("Implementar página de cadastro"), full)
        self.assertEqual(self.agent_ids("Implementar formulario de contato"), full)
        self.assertEqual(self.agent_ids("Desenhar as telas do app"), ["ui_ux_designer"])

    def test_screen_word_inside_other_word_is_not_ui(self):
        # "paginação" and "telefone" must not match "pagina" or "tela".
        self.assertEqual(
            self.agent_ids("Implementar paginação da API de telefone"),
            ["software_engineer", "qa_engineer"],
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


class RunnerFailureContractTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.original_db_path = storage.DB_PATH
        storage.DB_PATH = Path(self.temp_dir.name) / "office.db"
        storage.initialize_database()

    def tearDown(self):
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def invoke_runner(self, provider, *, finish=None, create=None):
        with patch.object(runner, "get_agent", return_value={"name": "QA Engineer"}), \
             patch.object(runner, "get_provider", return_value=provider), \
             patch.object(runner, "create_execution", create or storage.create_execution), \
             patch.object(runner, "finish_execution", finish or storage.finish_execution):
            return runner.run_agent("qa_engineer", "validate", task_id=None)

    def test_success_requires_confirmed_execution_persistence(self):
        result = self.invoke_runner(lambda **_: "validated")
        self.assertEqual(result["status"], "completed")
        execution = storage.get_executions()[0]
        self.assertEqual(execution["status"], "completed")
        self.assertIsNone(execution["failure_category"])

    def test_invalid_provider_is_typed_configuration_failure_before_execution(self):
        with patch.dict("os.environ", {"AI_PROVIDER": "unknown"}), \
             patch.object(runner, "get_agent", return_value={"name": "QA Engineer"}):
            with self.assertRaises(ProviderConfigurationFailure) as raised:
                runner.run_agent("qa_engineer", "validate")
        self.assertEqual(raised.exception.code, "PROVIDER_UNSUPPORTED")
        self.assertEqual(storage.get_executions(), [])

    def test_missing_provider_credentials_are_configuration_failure(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            with self.assertRaises(ConfigurationFailure) as raised:
                openai_provider.generate_response("QA", "instructions", "task", "qa", "model")
        self.assertEqual(raised.exception.code, "PROVIDER_CREDENTIALS_MISSING")

    def test_openai_typed_errors_are_classified_without_message_matching(self):
        if not OPENAI_SDK_AVAILABLE:
            self.skipTest("OpenAI SDK is not installed in this Python environment")

        import httpx
        from openai import APITimeoutError, APIConnectionError, APIStatusError

        self.assertTrue(issubclass(APITimeoutError, APIConnectionError))
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        cases = (
            (APITimeoutError(request=request), ProviderTimeoutFailure, "PROVIDER_TIMEOUT"),
            (APIConnectionError(request=request), ProviderUnavailableFailure,
             "PROVIDER_COMMUNICATION_ERROR"),
            (APIStatusError(
                "server error", response=httpx.Response(503, request=request), body=None
            ), ProviderRequestFailure, "PROVIDER_REQUEST_REJECTED"),
        )
        for sdk_error, expected_failure, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                client = types.SimpleNamespace(
                    responses=types.SimpleNamespace(
                        create=lambda _error=sdk_error, **_: (_ for _ in ()).throw(_error)
                    )
                )
                with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}), \
                     patch.object(openai_provider, "OpenAI", return_value=client):
                    with self.assertRaises(expected_failure) as raised:
                        openai_provider.generate_response("QA", "instructions", "task", "qa", "model")
                self.assertEqual(raised.exception.code, expected_code)

    def test_provider_timeout_and_unavailability_keep_typed_categories(self):
        for failure_type, expected_code in (
            (ProviderTimeoutFailure, "PROVIDER_TIMEOUT"),
            (ProviderUnavailableFailure, "PROVIDER_COMMUNICATION_ERROR"),
        ):
            with self.subTest(code=expected_code):
                with self.assertRaises(failure_type) as raised:
                    self.invoke_runner(
                        lambda **_: (_ for _ in ()).throw(
                            failure_type("safe provider failure", stage="provider_request")
                        )
                    )
                self.assertEqual(raised.exception.code, expected_code)
                execution = storage.get_executions()[0]
                self.assertEqual(execution["failure_category"], "provider")
                self.assertEqual(execution["failure_code"], expected_code)
                self.assertEqual(execution["error"], "safe provider failure")

    def test_unexpected_failure_is_sanitized_and_persisted(self):
        with self.assertRaises(ExecutionFailure) as raised:
            self.invoke_runner(lambda **_: (_ for _ in ()).throw(RuntimeError("secret token")))
        self.assertEqual(raised.exception.code, "AGENT_UNEXPECTED_ERROR")
        execution = storage.get_executions()[0]
        self.assertEqual(execution["failure_category"], "agent_execution")
        self.assertNotIn("secret token", execution["error"])

    def test_execution_creation_failure_is_typed(self):
        with self.assertRaises(PersistenceFailure) as raised:
            self.invoke_runner(
                lambda **_: "ok",
                create=lambda **_: (_ for _ in ()).throw(OSError("disk failed")),
            )
        self.assertEqual(raised.exception.code, "EXECUTION_CREATE_FAILED")
        self.assertEqual(storage.get_executions(), [])

    def test_execution_finish_exception_or_false_never_reports_success(self):
        for finish in (
            lambda **_: (_ for _ in ()).throw(OSError("database error")),
            lambda **_: False,
        ):
            with self.subTest(finish=finish):
                with self.assertRaises(PersistenceFailure) as raised:
                    self.invoke_runner(lambda **_: "ok", finish=finish)
                self.assertEqual(raised.exception.code, "EXECUTION_FINISH_FAILED")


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

    def recording_runner(
        self, agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None
    ):
        with self.call_lock:
            self.calls.append((agent_id, task, task_id, plan_id))
            self.observed_plan_statuses.append(storage.get_task_plan(task_id)["status"])
        if self.delay:
            time.sleep(self.delay)

        now = datetime.now(timezone.utc).isoformat()
        execution_id = storage.create_execution(
            task_id, agent_id, task, now, plan_id=plan_id
        )
        if agent_id == self.fail_agent:
            raise ExecutionFailure(
                "simulated failure", stage="agent_execution",
                execution_id=execution_id, code="AGENT_UNEXPECTED_ERROR",
            )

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
        plan_id = response["plan"]["plan_id"]
        self.assertTrue(all(call[3] == plan_id for call in self.calls))
        self.assertTrue(all(
            row["plan_id"] == plan_id
            for row in storage.get_executions(task_id=task_id)
        ))
        self.assertIn("output from software_engineer", self.calls[1][1])
        self.assertEqual(response["plan"]["status"], "completed")
        self.assertEqual(response["plan"]["execution_order"], expected)
        self.assertEqual(len(storage.get_task_plan_revisions(task_id)), 1)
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

    def test_ollama_quality_warnings_log_identifiers_and_codes_only(self):
        task_id = self.create_pending_task("Design and implement the user interface")
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}), \
             patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "check_quality", return_value=["MISSING_CODE_BLOCK"]), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = orchestrator.orchestrate_task(task_id)

        self.assertEqual(response["status"], "completed")
        self.assertEqual(warning.call_count, 3)
        for call in warning.call_args_list:
            message, logged_task_id, execution_id, agent_id, codes = call.args
            self.assertEqual(
                message,
                "quality_check_warnings task_id=%s execution_id=%s agent_id=%s codes=%s",
            )
            self.assertEqual(logged_task_id, task_id)
            self.assertIsNotNone(execution_id)
            self.assertIn(agent_id, ("ui_ux_designer", "software_engineer", "qa_engineer"))
            self.assertEqual(codes, "MISSING_CODE_BLOCK")
            self.assertNotIn("output from", str(call.args))

    def test_quality_check_error_does_not_change_successful_orchestration(self):
        task_id = self.create_pending_task("Design and implement the user interface")
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}), \
             patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "check_quality", side_effect=RuntimeError("checker")), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = orchestrator.orchestrate_task(task_id)

        self.assertEqual(response["status"], "completed")
        self.assertEqual(warning.call_count, 0)

    def test_quality_log_error_does_not_change_successful_orchestration(self):
        task_id = self.create_pending_task("Design the visual layout")
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}), \
             patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "check_quality", return_value=["ECHOED_INPUT"]), \
             patch.object(orchestrator.logger, "warning", side_effect=RuntimeError("logger")):
            response = orchestrator.orchestrate_task(task_id)

        self.assertEqual(response["status"], "completed")

    def test_engineer_code_is_saved_once_per_task(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "save_engineer_code") as save:
            orchestrator.orchestrate_task(task_id)

        save.assert_called_once_with(task_id, "output from software_engineer")

    def test_code_save_error_does_not_change_successful_orchestration(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "save_engineer_code", side_effect=OSError("disk")):
            response = orchestrator.orchestrate_task(task_id)

        self.assertEqual(response["status"], "completed")

    def test_quality_checks_are_skipped_for_other_providers(self):
        for provider in ("mock", "openai"):
            with self.subTest(provider=provider):
                self.calls = []
                task_id = self.create_pending_task("Design the visual layout")
                with patch.dict("os.environ", {"AI_PROVIDER": provider}), \
                     patch.object(orchestrator, "run_agent", self.recording_runner), \
                     patch.object(orchestrator, "check_quality") as check_quality, \
                     patch.object(orchestrator.logger, "warning") as warning:
                    response = orchestrator.orchestrate_task(task_id)
                self.assertEqual(response["status"], "completed")
                check_quality.assert_not_called()
                warning.assert_not_called()

    def test_ollama_correction_is_disabled_by_default_and_without_warnings(self):
        for enabled, warnings, count in ((False, ["MISSING_CODE_BLOCK"], 2),
                                         (True, [], 2)):
            with self.subTest(enabled=enabled, warnings=warnings):
                self.calls = []
                task_id = self.create_pending_task("Implement the backend API")
                answers = iter(["original code", "qa output"])
                def run(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
                    self.calls.append(agent_id)
                    return {"agent_id": agent_id, "agent_name": agent_id,
                            "provider": "ollama", "model": "test", "status": "completed",
                            "response": next(answers)}
                with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
                    "OLLAMA_CORRECTION_ENABLED": "true" if enabled else "false"}, clear=True), \
                     patch.object(orchestrator, "run_agent", side_effect=run), \
                     patch.object(orchestrator, "check_quality",
                                  side_effect=lambda _a, _i, response: warnings if response == "original code" else []):
                    orchestrator.orchestrate_task(task_id)
                self.assertEqual(len(self.calls), count)
                self.assertEqual(self.calls, ["software_engineer", "qa_engineer"])

    def test_ollama_correction_adoption_and_discard_rules_and_single_call(self):
        for corrected, expected in ((["MISSING_CODE_BLOCK"], "original code"),
                                    ([], "corrected code"),
                                    (["ECHOED_INPUT"], "corrected code"),
                                    (["MISSING_CODE_BLOCK", "ECHOED_INPUT"], "original code")):
            with self.subTest(corrected=corrected):
                self.calls = []
                task_id = self.create_pending_task("Implement the backend API")
                answers = iter(["original code", "corrected code", "qa output"])
                def run(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
                    self.calls.append((agent_id, task, orchestration))
                    return {"agent_id": agent_id, "agent_name": agent_id,
                            "provider": "ollama", "model": "test", "status": "completed",
                            "response": next(answers), "execution_id": len(self.calls)}
                def quality(_agent, _input, response):
                    return (["MISSING_CODE_BLOCK", "ECHOED_INPUT"] if response == "original code"
                            else corrected if response == "corrected code" else [])
                with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
                    "OLLAMA_CORRECTION_ENABLED": "true"}, clear=True), \
                     patch.object(orchestrator, "run_agent", side_effect=run), \
                     patch.object(orchestrator, "check_quality", side_effect=quality), \
                     patch.object(orchestrator.logger, "warning") as warning:
                    result = orchestrator.orchestrate_task(task_id)
                self.assertEqual(len(self.calls), 3)
                self.assertFalse(self.calls[1][2])
                self.assertIn(expected, self.calls[2][1])
                self.assertEqual(result["executions"][0]["response"], expected)
                if corrected == ["ECHOED_INPUT"]:
                    self.assertEqual(result["executions"][0]["execution_id"], 2)
                    warning.assert_any_call(
                        "quality_check_warnings task_id=%s execution_id=%s agent_id=%s codes=%s",
                        task_id, 2, "software_engineer", "ECHOED_INPUT",
                    )
                self.assertEqual(storage.get_task(task_id)["status"], "completed")

    def test_correction_prompt_cites_offending_lines_with_fix(self):
        previous = (
            "```python\n"
            "app.config['SECRET_KEY'] = 'seu_chave_secreta'\n"
            "app.run(debug=True)\n"
            "```"
        )
        prompt = orchestrator._correction_input(
            {"title": "API", "description": "Login"},
            previous,
            ["HARDCODED_SECRET", "DEBUG_ENABLED"],
        )
        self.assertIn("Linhas que precisam mudar", prompt)
        self.assertIn("- Troque: app.run(debug=True)\n  Por: app.run(debug=False)", prompt)
        self.assertIn("Por: app.config['SECRET_KEY'] = os.environ.get(\"SECRET_KEY\")", prompt)

    def test_correction_prompt_without_security_codes_has_no_lines_section(self):
        prompt = orchestrator._correction_input(
            {"title": "API", "description": "Login"}, "texto", ["MISSING_CODE_BLOCK"],
        )
        self.assertNotIn("Linhas que precisam mudar", prompt)

    def test_correction_prompt_describes_all_engineer_warnings_in_portuguese(self):
        prompt = orchestrator._correction_input(
            {"title": "Cadastro", "description": "Criar formulário"},
            "resposta anterior",
            ["ECHOED_INPUT", "MISSING_CODE_BLOCK", "HTML_INPUT_WITHOUT_FORM",
             "HTML_INPUT_WITHOUT_LABEL"],
        )
        for required in (
            "Não repita o pedido",
            "um único bloco de código completo",
            "campos de e-mail, senha e texto dentro de um <form>",
            "rótulo acessível",
        ):
            self.assertIn(required, prompt)
        self.assertNotIn("Responda em português simples", prompt)

    def test_html_correction_is_checked_against_original_engineer_input(self):
        task_id = self.create_pending_task("Implement an API", "Add a customer form")
        css = "\n".join(
            f".panel-{index} {{ color: #123; padding: 12px; margin: 4px; }}"
            for index in range(80)
        )
        original = (
            "```html\n<style>\n" + css + "\n</style>\n"
            "<body><input id=\"email\" type=\"email\">"
            "<input id=\"password\" type=\"password\"></body>\n```"
        )
        corrected = (
            "```html\n<style>\n" + css + "\n</style>\n"
            "<body><form><label for=\"email\">E-mail</label>"
            "<input id=\"email\" type=\"email\">"
            "<label for=\"password\">Senha</label>"
            "<input id=\"password\" type=\"password\"></form></body>\n```"
        )
        self.calls = []
        answers = iter([original, corrected, "QA output"])

        def run(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            self.calls.append((agent_id, task, orchestration))
            return {"agent_id": agent_id, "agent_name": agent_id,
                    "provider": "ollama", "model": "test", "status": "completed",
                    "response": next(answers), "execution_id": len(self.calls)}

        with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
            "OLLAMA_CORRECTION_ENABLED": "true"}, clear=True), \
             patch.object(orchestrator, "run_agent", side_effect=run):
            result = orchestrator.orchestrate_task(task_id)

        self.assertEqual(len(self.calls), 3)
        self.assertEqual(result["executions"][0]["response"], corrected)
        self.assertEqual(result["executions"][0]["execution_id"], 2)
        self.assertIn(corrected, self.calls[2][1])

    def test_failed_correction_is_failed_execution_and_does_not_fail_task_or_plan(self):
        task_id = self.create_pending_task("Implement the backend API", "Build an API")
        responses = iter(["original code", "qa output"])

        def provider(**_kwargs):
            value = next(responses)
            if value == "original code":
                return value
            if value == "qa output":
                return value
            raise AssertionError("Unexpected provider call")

        original_provider = provider
        def selective_provider(**kwargs):
            if "Resposta anterior do engenheiro" in kwargs["task"]:
                raise ProviderRequestFailure("Provider rejected or could not complete the request.",
                                              stage="provider_request")
            return original_provider(**kwargs)

        with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
            "OLLAMA_CORRECTION_ENABLED": "true"}, clear=True), \
             patch.object(runner, "get_agent", side_effect=lambda agent: {"name": agent}), \
             patch.object(runner, "get_provider", return_value=selective_provider), \
             patch.object(orchestrator, "check_quality",
                          side_effect=lambda _a, _i, response: ["MISSING_CODE_BLOCK"]
                          if response == "original code" else []):
            result = orchestrator.orchestrate_task(task_id)

        executions = list(reversed(storage.get_executions(task_id=task_id)))
        self.assertEqual([item["status"] for item in executions],
                         ["completed", "failed", "completed"])
        self.assertEqual(executions[0]["output"], "original code")
        self.assertEqual(executions[1]["failure_code"], "PROVIDER_REQUEST_REJECTED")
        self.assertEqual(executions[0]["plan_id"], executions[1]["plan_id"])
        self.assertEqual(storage.get_task(task_id)["status"], "completed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "completed")
        self.assertEqual(result["executions"][0]["response"], "original code")

    def _run_with_sandbox(self, sandbox_statuses, quality=None, env=None):
        """Orchestrate an engineer+QA task with faked sandbox results in order."""
        self.calls = []
        task_id = self.create_pending_task("Implement the backend API")
        answers = iter(["original code", "corrected code", "qa output"])

        def run(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            self.calls.append((agent_id, task, orchestration))
            return {"agent_id": agent_id, "agent_name": agent_id,
                    "provider": "ollama", "model": "test", "status": "completed",
                    "response": next(answers), "execution_id": len(self.calls)}

        statuses = iter(sandbox_statuses)
        tested = []

        def fake_sandbox(_task_id, _response):
            tested.append(_response)
            status = next(statuses)
            if status is None:
                return None
            return {"status": status, "summary": f"1 {status}",
                    "output": "E   assert -1 == 5" if status != "passed" else ""}

        environ = {"AI_PROVIDER": "ollama", "OLLAMA_CORRECTION_ENABLED": "true"}
        environ.update(env or {})
        with patch.dict("os.environ", environ, clear=True), \
             patch.object(orchestrator, "run_agent", side_effect=run), \
             patch.object(orchestrator, "_save_and_test_code", side_effect=fake_sandbox), \
             patch.object(orchestrator, "check_quality",
                          side_effect=quality or (lambda _a, _i, _r: [])), \
             patch.object(orchestrator.logger, "warning") as warning:
            result = orchestrator.orchestrate_task(task_id)
        return task_id, result, tested, warning

    def test_pytest_failure_triggers_one_correction_and_adopts_when_it_passes(self):
        task_id, result, tested, warning = self._run_with_sandbox(["failed", "passed"])

        self.assertEqual([call[0] for call in self.calls],
                         ["software_engineer", "software_engineer", "qa_engineer"])
        self.assertFalse(self.calls[1][2])
        self.assertIn("Saída do pytest:\nE   assert -1 == 5", self.calls[1][1])
        self.assertIn("original code", self.calls[1][1])
        self.assertEqual(tested, ["original code", "corrected code"])
        self.assertEqual(result["executions"][0]["response"], "corrected code")
        self.assertEqual(result["executions"][0]["execution_id"], 2)
        self.assertIn("corrected code", self.calls[2][1])
        warning.assert_any_call(
            "sandbox_correction task_id=%s execution_id=%s result=%s "
            "status_before=%s status_after=%s",
            task_id, 2, "adotada", "failed", "passed",
        )
        self.assertEqual(storage.get_task(task_id)["status"], "completed")

    def test_pytest_correction_is_discarded_when_still_failing_or_adds_warnings(self):
        def worse_quality(_agent, _input, response):
            return ["DANGEROUS_CALL"] if response == "corrected code" else []

        for statuses, quality in ((["failed", "failed"], None),
                                  (["failed", None], None),
                                  (["error", "passed"], worse_quality)):
            with self.subTest(statuses=statuses):
                task_id, result, _tested, warning = self._run_with_sandbox(statuses, quality)
                self.assertEqual(len(self.calls), 3)
                self.assertEqual(result["executions"][0]["response"], "original code")
                self.assertIn("original code", self.calls[2][1])
                warning.assert_any_call(
                    "sandbox_correction task_id=%s execution_id=%s result=%s "
                    "status_before=%s status_after=%s",
                    task_id, 2, "descartada", statuses[0], statuses[1] or "none",
                )

    def test_pytest_correction_is_skipped_when_not_needed_or_disabled(self):
        cases = (
            (["passed"], {}),
            (["unavailable"], {}),
            ([None], {}),
            (["failed"], {"OLLAMA_CORRECTION_ENABLED": "false"}),
            (["failed"], {"AI_PROVIDER": "mock"}),
        )
        for statuses, env in cases:
            with self.subTest(statuses=statuses, env=env):
                _task_id, result, tested, _warning = self._run_with_sandbox(statuses, env=env)
                self.assertEqual([call[0] for call in self.calls],
                                 ["software_engineer", "qa_engineer"])
                self.assertEqual(len(tested), 1)

    def test_missing_tests_trigger_correction_asking_for_tests(self):
        task_id, result, tested, warning = self._run_with_sandbox(["no_tests", "passed"])

        self.assertEqual([call[0] for call in self.calls],
                         ["software_engineer", "software_engineer", "qa_engineer"])
        prompt = self.calls[1][1]
        self.assertIn("Seu código Python não tem testes pytest.", prompt)
        self.assertIn("def test_", prompt)
        self.assertNotIn("Saída do pytest", prompt)
        self.assertEqual(result["executions"][0]["response"], "corrected code")
        warning.assert_any_call(
            "sandbox_correction task_id=%s execution_id=%s result=%s "
            "status_before=%s status_after=%s",
            task_id, 2, "adotada", "no_tests", "passed",
        )

    def test_pytest_failure_prompt_asks_whether_code_or_expected_value_is_wrong(self):
        prompt = orchestrator._pytest_correction_input(
            {"title": "Validar CPF", "description": "validar_cpf(cpf)"},
            "codigo anterior",
            {"status": "failed", "summary": "1 failed", "output": "E assert False"},
        )
        for phrase in ("valor esperado do teste", "corrija o código",
                       "gerado com o próprio cálculo", "sem remover a verificação",
                       "Não apague nem enfraqueça", "E assert False"):
            self.assertIn(phrase.casefold(), prompt.casefold())

    def test_pytest_timeout_gets_its_own_correction_prompt(self):
        task_id, result, tested, warning = self._run_with_sandbox(["timeout", "passed"])
        prompt = self.calls[1][1]
        for phrase in ("passaram do tempo limite", "laço sem fim", "sem random nem while True"):
            self.assertIn(phrase, prompt)
        self.assertEqual(result["executions"][0]["response"], "corrected code")
        warning.assert_any_call(
            "sandbox_correction task_id=%s execution_id=%s result=%s "
            "status_before=%s status_after=%s",
            task_id, 2, "adotada", "timeout", "passed",
        )

    def test_pytest_error_without_output_does_not_trigger_correction(self):
        self.assertFalse(orchestrator._needs_pytest_correction(
            {"status": "error", "summary": "pedido inválido", "output": ""}))
        self.assertTrue(orchestrator._needs_pytest_correction(
            {"status": "error", "output": "ImportError while importing"}))
        self.assertFalse(orchestrator._needs_pytest_correction(None))

    def test_pytest_correction_error_keeps_original_and_completes_task(self):
        task_id = self.create_pending_task("Implement the backend API")
        self.calls = []

        def run(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            self.calls.append(agent_id)
            if "Os testes pytest do seu código falharam" in task:
                raise RuntimeError("provider down")
            return {"agent_id": agent_id, "agent_name": agent_id,
                    "provider": "ollama", "model": "test", "status": "completed",
                    "response": "original code" if agent_id == "software_engineer" else "qa",
                    "execution_id": len(self.calls)}

        with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
            "OLLAMA_CORRECTION_ENABLED": "true"}, clear=True), \
             patch.object(orchestrator, "run_agent", side_effect=run), \
             patch.object(orchestrator, "check_quality", return_value=[]), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "failed", "output": "E assert"}), \
             patch.object(orchestrator.logger, "warning") as warning:
            result = orchestrator.orchestrate_task(task_id)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["executions"][0]["response"], "original code")
        warning.assert_any_call(
            "sandbox_correction task_id=%s execution_id=%s result=%s "
            "status_before=%s status_after=%s",
            task_id, "none", "falhou", "failed", "none",
        )

    def test_qa_receives_real_pytest_result_of_the_code_it_reviews(self):
        cases = (
            (["passed"], {}, "Status: passed\nResumo: 1 passed", False),
            (["failed"], {"OLLAMA_CORRECTION_ENABLED": "false"},
             "Status: failed\nResumo: 1 failed\nSaída do pytest:\nE   assert -1 == 5", False),
            (["failed", "passed"], {}, "Status: passed\nResumo: 1 passed", True),
            (["failed", "failed"], {}, "Status: failed\nResumo: 1 failed", False),
        )
        for statuses, env, expected, corrected in cases:
            with self.subTest(statuses=statuses, env=env):
                _task_id, result, _tested, _warning = self._run_with_sandbox(statuses, env=env)
                qa_agent, qa_input, _orchestration = self.calls[-1]
                self.assertEqual(qa_agent, "qa_engineer")
                self.assertIn("Resultado do pytest (executado de verdade no sandbox isolado):",
                              qa_input)
                self.assertIn(expected, qa_input)
                self.assertIn("corrected code" if corrected else "original code", qa_input)
                engineer = result["executions"][0]
                self.assertEqual(engineer["sandbox_tests"]["status"], expected.split("\n")[0][8:])
                self.assertNotIn("sandbox_tests", result["executions"][1])

    def test_qa_input_has_no_pytest_section_without_sandbox_result(self):
        _task_id, result, _tested, _warning = self._run_with_sandbox([None])
        self.assertNotIn("Resultado do pytest", self.calls[-1][1])
        self.assertNotIn("sandbox_tests", result["executions"][0])

    def test_sandbox_summary_truncates_output_and_structured_input_includes_it(self):
        summary = orchestrator._sandbox_summary(
            {"status": "failed", "summary": "1 failed", "output": "x" * 2000, "task_id": 7})
        self.assertEqual(set(summary), {"status", "summary", "output"})
        self.assertEqual(len(summary["output"]), 800)
        prior = [{"agent_id": "software_engineer", "response": "code",
                  "sandbox_tests": {"status": "passed", "summary": "3 passed", "output": ""}}]
        with patch.dict("os.environ", {"AI_PROVIDER": "mock"}):
            text = orchestrator._orchestration_input(
                make_task("API"), "qa_engineer", "Validate", prior)
        self.assertIn("Status: passed\nResumo: 3 passed", text)
        self.assertNotIn("Saída do pytest", text)

    def _engineer_executions(self, task_id):
        return list(reversed(storage.get_executions(task_id=task_id, agent_id="software_engineer")))

    def test_sandbox_result_is_saved_on_the_engineer_execution(self):
        task_id = self.create_pending_task("Implement the backend API")
        sandbox = {"status": "passed", "summary": "3 passed in 0.05s", "output": "..."}
        with patch.object(orchestrator, "run_agent", self.recording_runner),              patch.object(orchestrator, "_save_and_test_code", return_value=sandbox):
            response = orchestrator.orchestrate_task(task_id)

        self.assertEqual(response["status"], "completed")
        engineer = self._engineer_executions(task_id)[0]
        self.assertEqual((engineer["sandbox_status"], engineer["sandbox_summary"],
                          engineer["sandbox_output"]), ("passed", "3 passed in 0.05s", "..."))
        qa = storage.get_executions(task_id=task_id, agent_id="qa_engineer")[0]
        self.assertIsNone(qa["sandbox_status"])

    def test_original_and_correction_each_keep_their_own_sandbox_result(self):
        task_id = self.create_pending_task("Implement the backend API")
        results = iter([
            {"status": "failed", "summary": "1 failed", "output": "E assert -1 == 5"},
            {"status": "passed", "summary": "3 passed", "output": ""},
        ])
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama",
            "OLLAMA_CORRECTION_ENABLED": "true"}, clear=True),              patch.object(orchestrator, "run_agent", self.recording_runner),              patch.object(orchestrator, "check_quality", return_value=[]),              patch.object(orchestrator, "_save_and_test_code",
                          side_effect=lambda *_args: next(results)):
            orchestrator.orchestrate_task(task_id)

        original, correction = self._engineer_executions(task_id)
        self.assertEqual((original["sandbox_status"], original["sandbox_output"]),
                         ("failed", "E assert -1 == 5"))
        self.assertEqual(correction["sandbox_status"], "passed")

    def test_no_sandbox_result_leaves_columns_empty(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner),              patch.object(orchestrator, "_save_and_test_code", return_value=None):
            orchestrator.orchestrate_task(task_id)
        self.assertIsNone(self._engineer_executions(task_id)[0]["sandbox_status"])

    def test_sandbox_result_save_error_does_not_change_orchestration(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner),              patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "passed", "summary": "1 passed"}),              patch.object(orchestrator, "save_execution_sandbox_result",
                          side_effect=RuntimeError("db locked")),              patch.object(orchestrator.logger, "warning") as warning:
            response = orchestrator.orchestrate_task(task_id)
        self.assertEqual(response["status"], "completed")
        warning.assert_any_call("sandbox_result_save_failed execution_id=%s",
                                self._engineer_executions(task_id)[0]["id"])

    def test_save_execution_sandbox_result_truncates_and_ignores_bad_ids(self):
        task_id = self.create_pending_task("Implement the backend API")
        execution_id = storage.create_execution(
            task_id, "software_engineer", "input", datetime.now(timezone.utc).isoformat())
        self.assertTrue(storage.save_execution_sandbox_result(
            execution_id, "failed", "1 failed", "x" * 1000 + "END"))
        saved = storage.get_execution(execution_id)
        self.assertEqual(len(saved["sandbox_output"]), 800)
        self.assertTrue(saved["sandbox_output"].endswith("END"))
        for bad in (None, "none", True, 999999):
            self.assertFalse(storage.save_execution_sandbox_result(bad, "passed", "", ""))

    def test_qa_report_starts_with_real_pytest_line_in_response_and_history(self):
        task_id = self.create_pending_task("Implement the backend API")
        sandbox = {"status": "passed", "summary": "3 passed in 0.02s", "output": ""}
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "_save_and_test_code", return_value=sandbox):
            result = orchestrator.orchestrate_task(task_id)

        expected = ("Testes automáticos (pytest no sandbox): passed (3 passed in 0.02s)"
                    "\n\noutput from qa_engineer")
        self.assertEqual(result["executions"][1]["response"], expected)
        qa = storage.get_executions(task_id=task_id, agent_id="qa_engineer")[0]
        self.assertEqual(qa["output"], expected)
        engineer = self._engineer_executions(task_id)[0]
        self.assertEqual(engineer["output"], "output from software_engineer")

    def test_qa_report_replaces_models_own_pytest_line(self):
        report = orchestrator._stamp_qa_report(
            1,
            {"agent_id": "qa_engineer", "execution_id": None,
             "response": "Testes automáticos (pytest no sandbox): failed (inventado)\n"
                         "Caso 1: soma\nStatus: não executado"},
            [{"agent_id": "software_engineer",
              "sandbox_tests": {"status": "passed", "summary": "3 passed"}}],
        )["response"]
        self.assertEqual(report, "Testes automáticos (pytest no sandbox): passed (3 passed)"
                                 "\n\nCaso 1: soma\nStatus: não executado")

    def test_qa_report_is_unchanged_without_sandbox_result(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "_save_and_test_code", return_value=None):
            result = orchestrator.orchestrate_task(task_id)
        self.assertEqual(result["executions"][1]["response"], "output from qa_engineer")

    def test_qa_stamp_save_error_keeps_stamped_response_and_completes(self):
        task_id = self.create_pending_task("Implement the backend API")
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "_save_and_test_code",
                          return_value={"status": "passed", "summary": "1 passed"}), \
             patch.object(orchestrator, "set_execution_output", side_effect=RuntimeError("db")):
            result = orchestrator.orchestrate_task(task_id)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["executions"][1]["response"].startswith("Testes automáticos"))

    def test_final_code_failing_pytest_flags_task_for_human(self):
        cases = (
            # statuses, env, expected code (None = no flag)
            (["failed"], {"OLLAMA_CORRECTION_ENABLED": "false"}, "SANDBOX_TESTS_FAILED"),
            (["failed", "failed"], {}, "SANDBOX_TESTS_FAILED"),
            (["error", "passed"], {}, None),
            (["timeout", "timeout"], {}, "SANDBOX_TIMEOUT"),
            (["timeout"], {"OLLAMA_CORRECTION_ENABLED": "false"}, "SANDBOX_TIMEOUT"),
            (["timeout", "passed"], {}, None),
            (["passed"], {}, None),
            (["no_tests", "no_tests"], {}, "SANDBOX_NO_TESTS"),
            (["no_tests", "passed"], {}, None),
            (["unavailable"], {}, None),
            ([None], {}, None),
        )
        for statuses, env, expected in cases:
            with self.subTest(statuses=statuses, env=env):
                task_id, result, _tested, warning = self._run_with_sandbox(statuses, env=env)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(storage.get_task(task_id)["status"], "completed")
                if expected is None:
                    self.assertNotIn("decision", result)
                    self.assertIsNone(storage.get_task(task_id)["needs_human_reason"])
                    continue
                self.assertEqual(result["decision"]["decision"], "NEEDS_HUMAN")
                self.assertEqual(result["decision"]["code"], expected)
                reason = storage.get_task(task_id)["needs_human_reason"]
                self.assertEqual(reason, result["decision"]["reason"])
                self.assertEqual(result["task"]["needs_human_reason"], reason)
                warning.assert_any_call(
                    "quality_decision task_id=%s execution_id=%s code=%s decision=%s reason=%s",
                    task_id, result["executions"][0]["execution_id"], expected,
                    "NEEDS_HUMAN", reason,
                )

    def test_discarded_passing_correction_still_flags_original_failure(self):
        def worse_quality(_agent, _input, response):
            return ["DANGEROUS_CALL"] if response == "corrected code" else []

        task_id, result, _tested, _warning = self._run_with_sandbox(
            ["failed", "passed"], quality=worse_quality)
        self.assertEqual(result["executions"][0]["response"], "original code")
        self.assertEqual(result["decision"]["code"], "SANDBOX_TESTS_FAILED")

    def test_needs_human_save_error_does_not_change_orchestration(self):
        with patch.object(orchestrator, "set_task_needs_human", side_effect=RuntimeError("db")):
            task_id, result, _tested, warning = self._run_with_sandbox(
                ["failed"], env={"OLLAMA_CORRECTION_ENABLED": "false"})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["decision"]["decision"], "NEEDS_HUMAN")
        warning.assert_any_call("needs_human_save_failed task_id=%s", task_id)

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
        self.assertEqual(storage.get_task_plan_revisions(task_id)[0]["status"], "failed")
        self.assertEqual(raised.exception.plan["status"], "failed")
        self.assertTrue(all(status == "executing" for status in self.observed_plan_statuses))
        rows = list(reversed(storage.get_executions(task_id=task_id)))
        self.assertEqual([row["status"] for row in rows], ["completed", "failed"])
        failed = rows[-1]
        self.assertEqual(failed["failure_category"], "agent_execution")
        self.assertEqual(failed["failure_code"], "AGENT_UNEXPECTED_ERROR")

    def test_provider_failure_is_persisted_atomically_with_task_and_plan(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"

        def provider_failure(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            now = datetime.now(timezone.utc).isoformat()
            execution_id = storage.create_execution(
                task_id, agent_id, task, now, plan_id=plan_id
            )
            raise ProviderUnavailableFailure(
                "Provider could not be reached.", stage="provider_request",
                execution_id=execution_id,
            )

        with patch.object(orchestrator, "run_agent", provider_failure):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(raised.exception.category, "provider")
        self.assertEqual(raised.exception.code, "PROVIDER_COMMUNICATION_ERROR")
        self.assertEqual(storage.get_task(task_id)["status"], "failed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "failed")
        execution = storage.get_executions(task_id=task_id)[0]
        self.assertEqual(execution["status"], "failed")
        self.assertEqual(execution["failure_category"], "provider")

    def test_timeout_logs_retry_recommendation_without_retrying_agent(self):
        task_id = self.create_pending_task("Implement the API")

        def timeout(agent_id, task, task_id=None, plan_id=None, orchestration=False, model=None):
            now = datetime.now(timezone.utc).isoformat()
            execution_id = storage.create_execution(
                task_id, agent_id, task, now, plan_id=plan_id
            )
            raise ProviderTimeoutFailure(
                "private timeout detail", stage="provider_request",
                execution_id=execution_id,
            )

        with patch.object(orchestrator, "run_agent", timeout), \
             self.assertLogs(orchestrator.__name__, level="WARNING") as captured:
            with self.assertRaises(orchestrator.AgentExecutionFailure):
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(len(storage.get_executions(task_id=task_id)), 1)
        self.assertEqual(len(captured.output), 1)
        self.assertIn("decision=RETRY_ELIGIBLE", captured.output[0])
        self.assertIn("code=PROVIDER_TIMEOUT", captured.output[0])
        self.assertIn(
            f"execution_id={storage.get_executions(task_id=task_id)[0]['id']}",
            captured.output[0],
        )
        self.assertNotIn("private timeout detail", captured.output[0])

    def test_pre_execution_configuration_failure_logs_needs_human(self):
        task_id = self.create_pending_task("Implement the API")

        def invalid_config(*_, **__):
            raise ProviderConfigurationFailure(
                "private configuration detail", stage="provider_resolution",
                code="PROVIDER_UNSUPPORTED",
            )

        with patch.object(orchestrator, "run_agent", invalid_config), \
             self.assertLogs(orchestrator.__name__, level="WARNING") as captured:
            with self.assertRaises(orchestrator.AgentExecutionFailure):
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(len(storage.get_executions(task_id=task_id)), 0)
        self.assertEqual(len(captured.output), 1)
        self.assertIn("category=configuration", captured.output[0])
        self.assertIn("code=PROVIDER_UNSUPPORTED", captured.output[0])
        self.assertIn("decision=NEEDS_HUMAN", captured.output[0])
        self.assertIn("execution_id=none", captured.output[0])
        self.assertNotIn("private configuration detail", captured.output[0])

    def test_failure_persistence_error_logs_stop_once_and_preserves_original(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"

        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(
                 orchestrator, "fail_execution_and_task_plan",
                 side_effect=RuntimeError("private database detail"),
             ), \
             self.assertLogs(orchestrator.__name__, level="WARNING") as captured:
            with self.assertRaises(orchestrator.TaskStatusPersistenceError) as raised:
                orchestrator.orchestrate_task(task_id)

        self.assertIsInstance(raised.exception.original_failure, ExecutionFailure)
        self.assertEqual(len(captured.output), 1)
        self.assertIn("category=persistence", captured.output[0])
        self.assertIn("code=TERMINAL_FAILURE_PERSIST_FAILED", captured.output[0])
        self.assertIn("decision=STOP", captured.output[0])
        self.assertIn(
            f"execution_id={storage.get_executions(task_id=task_id)[0]['id']}",
            captured.output[0],
        )
        self.assertNotIn("private database detail", captured.output[0])

    def test_decision_error_does_not_change_failure_result(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator, "decide", side_effect=RuntimeError("decision failure")):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)
        self.assertEqual(raised.exception.code, "AGENT_UNEXPECTED_ERROR")

    def test_log_error_does_not_change_failure_result(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator.logger, "warning", side_effect=RuntimeError("log failure")):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)
        self.assertEqual(raised.exception.code, "AGENT_UNEXPECTED_ERROR")

    def test_success_does_not_register_failure_decision(self):
        task_id = self.create_pending_task("Design a visual layout")
        with patch.object(orchestrator, "run_agent", self.recording_runner), \
             patch.object(orchestrator.logger, "warning") as warning:
            response = orchestrator.orchestrate_task(task_id)
        self.assertEqual(response["status"], "completed")
        warning.assert_not_called()

    def test_pre_execution_configuration_failure_is_recorded_on_plan(self):
        task_id = self.create_pending_task("Implement the API")
        first = storage.save_task_plan(
            task_id, "Old objective", [{"agent_id": "ui_ux_designer"}],
            ["ui_ux_designer"], "First revision", "2026-01-01T00:00:00+00:00",
        )
        active_before = storage.save_task_plan(
            task_id, "Active objective", [{"agent_id": "software_engineer"}],
            ["software_engineer"], "Second revision", "2026-01-02T00:00:00+00:00",
        )
        old_revision_before = storage.get_task_plan_revisions(task_id)[0]
        revision_count_before = len(storage.get_task_plan_revisions(task_id))
        self.assertNotEqual(first["plan_id"], active_before["plan_id"])

        def invalid_config(*_, **__):
            raise ProviderConfigurationFailure(
                "The configured AI provider is not supported.",
                stage="provider_resolution", code="PROVIDER_UNSUPPORTED",
            )

        with patch.object(orchestrator, "run_agent", invalid_config):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(raised.exception.category, "configuration")
        self.assertEqual(storage.get_task(task_id)["status"], "failed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "failed")
        self.assertEqual(storage.get_task_plan(task_id)["failure_category"], "configuration")
        self.assertEqual(storage.get_task_plan(task_id)["failure_code"], "PROVIDER_UNSUPPORTED")
        revisions_after = storage.get_task_plan_revisions(task_id)
        self.assertEqual(len(revisions_after), revision_count_before)
        self.assertEqual(revisions_after[0], old_revision_before)
        self.assertEqual(revisions_after[1]["plan_id"], active_before["plan_id"])
        self.assertEqual(revisions_after[1]["status"], "failed")
        self.assertEqual(revisions_after[1]["failure_category"], "configuration")
        self.assertEqual(revisions_after[1]["failure_code"], "PROVIDER_UNSUPPORTED")
        self.assertEqual(storage.get_executions(task_id=task_id), [])

    def test_failure_transaction_rolls_back_execution_task_plan_and_revision(self):
        task_id = self.create_pending_task("Implement the API")
        plan = storage.save_task_plan(
            task_id, "Objective", [{"agent_id": "software_engineer"}],
            ["software_engineer"], "Summary", "2026-01-01T00:00:00+00:00",
        )
        claimed, _ = storage.claim_task_and_start_plan(
            task_id, "2026-01-02T00:00:00+00:00"
        )
        self.assertTrue(claimed)
        execution_id = storage.create_execution(
            task_id, "software_engineer", "input", "2026-01-02T00:00:01+00:00",
            plan_id=plan["plan_id"],
        )
        before = {
            "execution": storage.get_execution(execution_id),
            "task": storage.get_task(task_id),
            "plan": storage.get_task_plan(task_id),
            "revisions": storage.get_task_plan_revisions(task_id),
        }

        with storage.get_connection() as connection:
            connection.execute(f"""
                CREATE TRIGGER reject_active_revision_failure
                BEFORE UPDATE ON task_plan_revisions
                WHEN OLD.plan_id = {plan['plan_id']}
                BEGIN
                    SELECT RAISE(ABORT, 'forced revision update failure');
                END;
            """)
            connection.commit()

        with self.assertRaises(sqlite3.IntegrityError):
            storage.fail_execution_and_task_plan(
                task_id=task_id,
                execution_id=execution_id,
                failure_category="provider",
                failure_code="PROVIDER_COMMUNICATION_ERROR",
                error="Provider could not be reached.",
                updated_at="2026-01-02T00:00:02+00:00",
            )

        self.assertEqual(storage.get_execution(execution_id), before["execution"])
        self.assertEqual(storage.get_task(task_id), before["task"])
        self.assertEqual(storage.get_task_plan(task_id), before["plan"])
        self.assertEqual(storage.get_task_plan_revisions(task_id), before["revisions"])

    def test_execution_finish_failure_ends_orchestration_without_false_success(self):
        task_id = self.create_pending_task("Implement the API")
        with patch.object(runner, "get_agent", return_value={"name": "Engineer"}), \
             patch.object(runner, "get_provider", return_value=lambda **_: "done"), \
             patch.object(runner, "finish_execution", return_value=False):
            with self.assertRaises(orchestrator.AgentExecutionFailure) as raised:
                orchestrator.orchestrate_task(task_id)

        self.assertEqual(raised.exception.category, "persistence")
        self.assertEqual(raised.exception.code, "EXECUTION_FINISH_FAILED")
        self.assertEqual(storage.get_task(task_id)["status"], "failed")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "failed")
        execution = storage.get_executions(task_id=task_id)[0]
        self.assertEqual(execution["status"], "failed")
        self.assertEqual(execution["failure_category"], "persistence")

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

        with patch.object(orchestrator.logger, "warning") as warning:
            with self.assertRaises(orchestrator.TaskNotFoundError):
                orchestrator.orchestrate_task(-1)
        warning.assert_not_called()

    def test_ineligible_task_is_not_logged_as_orchestration_failure(self):
        task_id = self.create_pending_task("Implement the API")
        storage.update_task_status_manually(
            task_id, "completed", datetime.now(timezone.utc).isoformat(),
        )

        with patch.object(orchestrator.logger, "warning") as warning:
            with self.assertRaises(orchestrator.TaskNotEligibleError):
                orchestrator.orchestrate_task(task_id)

        warning.assert_not_called()

    def test_status_persistence_failure_is_reported(self):
        task_id = self.create_pending_task("Implement the API")
        self.fail_agent = "software_engineer"
        with patch.object(orchestrator, "run_agent", self.recording_runner), patch.object(
            orchestrator, "fail_execution_and_task_plan", side_effect=RuntimeError("database unavailable")
        ):
            with self.assertRaises(orchestrator.TaskStatusPersistenceError) as raised:
                orchestrator.orchestrate_task(task_id)
        self.assertEqual(storage.get_task(task_id)["status"], "in_progress")
        self.assertEqual(storage.get_task_plan(task_id)["status"], "executing")
        self.assertTrue(raised.exception.original_failure)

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
        self.assertEqual(len(storage.get_task_plan_revisions(task_id)), 1)

    def test_plan_revisions_are_append_only_and_latest_is_active(self):
        task_id = self.create_pending_task("Review the work")
        first = storage.save_task_plan(
            task_id,
            "First objective",
            [{"agent_id": "software_engineer"}],
            ["software_engineer"],
            "Initial plan",
            "2026-01-01T00:00:00+00:00",
        )
        second = storage.save_task_plan(
            task_id,
            "Updated objective",
            [{"agent_id": "qa_engineer"}],
            ["qa_engineer"],
            "Updated plan",
            "2026-01-02T00:00:00+00:00",
        )

        history = storage.get_task_plan_revisions(task_id)
        self.assertEqual([item["revision_number"] for item in history], [1, 2])
        self.assertNotEqual(first["plan_id"], second["plan_id"])
        self.assertEqual(history[0]["objective"], "First objective")
        self.assertEqual(history[0]["execution_order"], ["software_engineer"])
        self.assertEqual(history[1]["execution_order"], ["qa_engineer"])
        self.assertEqual(storage.get_task_plan(task_id)["plan_id"], second["plan_id"])
        self.assertEqual(storage.get_task_plan(task_id)["objective"], "Updated objective")

        other_task_id = self.create_pending_task("Another task")
        with self.assertRaisesRegex(ValueError, "must belong to its Task"):
            storage.create_execution(
                other_task_id,
                "software_engineer",
                "input",
                "2026-01-03T00:00:00+00:00",
                plan_id=second["plan_id"],
            )

    def test_execution_plan_link_is_optional_for_legacy_calls(self):
        task_id = self.create_pending_task("Run an individual agent")
        execution_id = storage.create_execution(
            task_id, "software_engineer", "legacy input", "2026-01-01T00:00:00+00:00"
        )
        execution = storage.get_execution(execution_id)
        self.assertIsNone(execution["plan_id"])

    def test_legacy_database_migrates_plan_and_leaves_execution_unlinked(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        current_db_path = storage.DB_PATH
        storage.DB_PATH = legacy_path
        try:
            connection = sqlite3.connect(legacy_path)
            try:
                connection.executescript("""
                    CREATE TABLE tasks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        description TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE agent_executions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id INTEGER,
                        agent_id TEXT NOT NULL,
                        input TEXT NOT NULL,
                        output TEXT,
                        status TEXT NOT NULL DEFAULT 'running',
                        error TEXT,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
                    );
                    CREATE TABLE task_plans (
                        plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id INTEGER NOT NULL UNIQUE,
                        objective TEXT NOT NULL,
                        selected_agents TEXT NOT NULL,
                        execution_order TEXT NOT NULL,
                        reasoning_summary TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'planned'
                            CHECK (status IN ('planned', 'executing', 'completed', 'failed')),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                    );
                    INSERT INTO tasks VALUES (17, 'Legacy task', 'Description', 'completed', 'a', 'b');
                    INSERT INTO agent_executions VALUES (31, 17, 'qa_engineer', 'input', 'output', 'completed', NULL, 'a', 'b');
                    INSERT INTO task_plans VALUES (9, 17, 'Legacy objective', '[{"agent_id":"qa_engineer"}]', '["qa_engineer"]', 'Legacy summary', 'completed', 'a', 'b');
                """)
                connection.commit()
            finally:
                connection.close()

            storage.initialize_database()
            self.assertEqual(storage.get_task_plan(17)["plan_id"], 9)
            self.assertEqual(storage.get_task_plan_revisions(17)[0]["revision_number"], 1)
            self.assertEqual(storage.get_task_plan_revisions(17)[0]["status"], "completed")
            self.assertIsNone(storage.get_execution(31)["plan_id"])
            with storage.get_connection() as migrated:
                self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
                execution_columns = {
                    row[1] for row in migrated.execute("PRAGMA table_info(agent_executions)")
                }
                self.assertIn("failure_category", execution_columns)
                self.assertIn("failure_code", execution_columns)
                for column in ("sandbox_status", "sandbox_summary", "sandbox_output"):
                    self.assertIn(column, execution_columns)
                task_columns = {
                    row[1] for row in migrated.execute("PRAGMA table_info(tasks)")
                }
                self.assertIn("needs_human_reason", task_columns)
                revision_columns = {
                    row[1] for row in migrated.execute("PRAGMA table_info(task_plan_revisions)")
                }
                self.assertIn("failure_category", revision_columns)
                self.assertIn("failure_code", revision_columns)
        finally:
            storage.DB_PATH = current_db_path


if __name__ == "__main__":
    unittest.main()
