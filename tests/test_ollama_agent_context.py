import os
import unittest
from unittest.mock import patch

from app.agents import runner
from app.core import orchestrator


class OllamaAgentContextTests(unittest.TestCase):
    TASK = {"id": 42, "title": "Criar API", "description": "Receber e validar pedidos."}

    def test_ollama_inputs_are_compact_and_forward_only_needed_output(self):
        prior = [
            {"agent_id": "ui_ux_designer", "response": "Especificação visual."},
            {"agent_id": "software_engineer", "response": "Implementação proposta."},
        ]
        with patch.dict(os.environ, {"AI_PROVIDER": "ollama"}):
            designer_input = orchestrator._orchestration_input(
                self.TASK, "ui_ux_designer", "ignored responsibility", prior
            )
            engineer_input = orchestrator._orchestration_input(
                self.TASK, "software_engineer", "ignored responsibility", prior[:1]
            )
            qa_input = orchestrator._orchestration_input(
                self.TASK, "qa_engineer", "ignored responsibility", prior
            )

        self.assertEqual(designer_input, (
            "Título: Criar API\n\nDescrição: Receber e validar pedidos."
        ))
        self.assertEqual(engineer_input, (
            "Título: Criar API\n\n"
            "Descrição: Receber e validar pedidos.\n\n"
            "Saída do designer:\nEspecificação visual."
        ))
        self.assertEqual(qa_input, (
            "Título: Criar API\n\n"
            "Descrição: Receber e validar pedidos.\n\n"
            "Saída do engenheiro:\nImplementação proposta."
        ))
        for value in (engineer_input, qa_input):
            self.assertNotIn("42", value)
            self.assertNotIn("BEGIN", value)
            self.assertNotIn("END", value)

    def test_ollama_uses_latest_available_output_when_preferred_agent_is_absent(self):
        prior = [
            {"agent_id": "qa_engineer", "response": "QA anterior."},
        ]
        with patch.dict(os.environ, {"AI_PROVIDER": "ollama"}):
            value = orchestrator._orchestration_input(
                self.TASK, "software_engineer", "ignored", prior
            )
        self.assertEqual(value.split("\n\n")[-1], "Saída anterior:\nQA anterior.")

    def test_mock_and_openai_inputs_keep_existing_format(self):
        expected = (
            "TASK ID: 42\n\n"
            "TASK TITLE: Criar API\n\n"
            "TASK DESCRIPTION:\nReceber e validar pedidos.\n\n"
            "ORCHESTRATION CONTEXT (software_engineer):\n"
            f"{orchestrator.ROLE_CONTEXTS['software_engineer']}\n"
            "PLANNED RESPONSIBILITY: implement\n\n"
            "PREVIOUS AGENT OUTPUTS (ordered, complete):\n\n"
            "--- BEGIN OUTPUT 1: ui_ux_designer ---\n"
            "Design.\n--- END OUTPUT 1: ui_ux_designer ---"
        )
        prior = [{"agent_id": "ui_ux_designer", "response": "Design."}]
        for provider in ("mock", "openai"):
            with self.subTest(provider=provider), patch.dict(
                os.environ, {"AI_PROVIDER": provider}
            ):
                actual = orchestrator._orchestration_input(
                    self.TASK, "software_engineer", "implement", prior
                )
            self.assertEqual(actual, expected)

    def _run_runner_and_capture_instructions(self, provider_name):
        captured = {}

        def provider(**kwargs):
            captured.update(kwargs)
            return "done"

        with patch.dict(os.environ, {"AI_PROVIDER": provider_name}, clear=True), \
             patch.object(runner, "get_agent", return_value={"name": "QA Engineer"}), \
             patch.object(runner, "get_provider", return_value=provider), \
             patch.object(runner, "create_execution", return_value=99), \
             patch.object(runner, "finish_execution", return_value=True):
            runner.run_agent("qa_engineer", "sample input")
        return captured["instructions"]

    def test_instructions_are_provider_specific(self):
        original = (runner.INSTRUCTIONS_DIR / "qa_engineer.md").read_text(encoding="utf-8")
        ollama = self._run_runner_and_capture_instructions("ollama")
        for provider in ("mock", "openai"):
            with self.subTest(provider=provider):
                self.assertEqual(self._run_runner_and_capture_instructions(provider), original)

        self.assertEqual(ollama, (
            runner.INSTRUCTIONS_DIR / "ollama" / "qa_engineer.md"
        ).read_text(encoding="utf-8"))
        self.assertNotEqual(ollama, original)
        self.assertLessEqual(len(ollama.splitlines()), 10)
        for agent_id, required in (
            ("ui_ux_designer", ("Não faça perguntas", "assuma", "8 itens", "Não repita")),
            ("software_engineer", ("único bloco", "Não afirme", "Não repita",
                                   "de memória", "CPF", "próprio cálculo")),
            ("qa_engineer", ("5 casos", "não executado", "não houver código", "repita a entrada")),
        ):
            content = (runner.INSTRUCTIONS_DIR / "ollama" / f"{agent_id}.md").read_text(
                encoding="utf-8"
            )
            self.assertLessEqual(len(content.splitlines()), 10)
            for phrase in required:
                self.assertIn(phrase.casefold(), content.casefold())


if __name__ == "__main__":
    unittest.main()
