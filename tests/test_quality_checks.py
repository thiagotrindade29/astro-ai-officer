import unittest

from app.core.quality_checks import check_quality, issue_lines


class QualityChecksTests(unittest.TestCase):
    def test_echoed_input_warns_for_full_echo_and_large_copied_block(self):
        self.assertIn(
            "ECHOED_INPUT",
            check_quality("ui_ux_designer", "Resuma este pedido", "Resuma este pedido"),
        )
        block = "trecho original importante " * 5
        result = check_quality("qa_engineer", f"Contexto: {block} fim", block)
        self.assertIn("ECHOED_INPUT", result)

    def test_software_engineer_without_code_fence_warns(self):
        self.assertEqual(
            check_quality("software_engineer", "implemente", "A solução é usar uma função."),
            ["MISSING_CODE_BLOCK"],
        )

    def test_email_or_password_input_outside_form_warns(self):
        response = '<input type="email" name="email" aria-label="Email">'
        result = check_quality("ui_ux_designer", "crie formulário", response)
        self.assertIn("HTML_INPUT_WITHOUT_FORM", result)
        self.assertNotIn("HTML_INPUT_WITHOUT_LABEL", result)

    def test_visible_input_without_associated_label_warns(self):
        response = '<form><input type="text" name="comment"></form>'
        self.assertEqual(
            check_quality("ui_ux_designer", "crie formulário", response),
            ["HTML_INPUT_WITHOUT_LABEL"],
        )

    def test_qa_without_execution_marker_warns(self):
        self.assertEqual(
            check_quality("qa_engineer", "valide", "Caso 1: validar erro 400."),
            ["QA_NOT_MARKED"],
        )

    def test_qa_marker_accepts_common_variations(self):
        for response in (
            "Caso 1: login válido\nStatus: Não executado",
            "Caso 1: login válido\nStatus: nao executado",
            "Casos 1 a 3: não executados",
            "Validação: NÃO EXECUTADA",
        ):
            with self.subTest(response=response):
                self.assertEqual(check_quality("qa_engineer", "valide", response), [])

    def test_qa_marker_requires_not_executed_not_just_executed(self):
        self.assertEqual(
            check_quality("qa_engineer", "valide", "Caso 1: executado com sucesso"),
            ["QA_NOT_MARKED"],
        )

    def test_associated_label_and_expected_agent_output_have_no_warnings(self):
        response = (
            '```html\n<form><label for="email">Email</label>'
            '<input id="email" type="email"></form>\n```'
        )
        self.assertEqual(
            check_quality("software_engineer", "crie tela de cadastro", response), []
        )

    def test_submit_input_with_value_in_form_has_no_warnings(self):
        response = '<form><input type="submit" value="Entrar"></form>'
        self.assertEqual(check_quality("ui_ux_designer", "crie formulário", response), [])

    def test_checkbox_for_show_password_outside_form_is_not_missing_form(self):
        response = '<input type="checkbox" name="show_password" aria-label="Mostrar senha">'
        result = check_quality("ui_ux_designer", "crie opção", response)
        self.assertNotIn("HTML_INPUT_WITHOUT_FORM", result)

    def test_label_wrapping_input_is_associated(self):
        response = '<label>Email <input type="email" name="email"></label>'
        result = check_quality("ui_ux_designer", "crie campo", response)
        self.assertNotIn("HTML_INPUT_WITHOUT_LABEL", result)

    def test_button_types_have_type_specific_label_requirements(self):
        for input_type in ("submit", "reset"):
            with self.subTest(input_type=input_type):
                result = check_quality(
                    "ui_ux_designer", "form", f'<input type="{input_type}">'
                )
                self.assertNotIn("HTML_INPUT_WITHOUT_LABEL", result)

        for attrs in ('type="button" value="Abrir"', 'type="button" aria-label="Abrir"'):
            with self.subTest(attrs=attrs):
                self.assertNotIn(
                    "HTML_INPUT_WITHOUT_LABEL",
                    check_quality("ui_ux_designer", "botão", f"<input {attrs}>")
                )
        self.assertIn(
            "HTML_INPUT_WITHOUT_LABEL",
            check_quality("ui_ux_designer", "botão", '<input type="button" value="  ">'),
        )

    def test_image_input_accepts_nonempty_alt(self):
        self.assertNotIn(
            "HTML_INPUT_WITHOUT_LABEL",
            check_quality("ui_ux_designer", "imagem", '<input type="image" alt="Buscar">'),
        )
        self.assertIn(
            "HTML_INPUT_WITHOUT_LABEL",
            check_quality("ui_ux_designer", "imagem", '<input type="image" alt="  ">'),
        )


class SecurityAndSyntaxChecksTests(unittest.TestCase):
    def _codes(self, code, lang="python"):
        return check_quality("software_engineer", "implemente", f"```{lang}\n{code}\n```")

    def test_task_22_flask_code_flags_secret_and_debug(self):
        code = (
            "from flask import Flask\n"
            "app = Flask(__name__)\n"
            "app.config['SECRET_KEY'] = 'seu_chave_secreta'\n"
            "if __name__ == '__main__':\n"
            "    app.run(debug=True)\n"
        )
        codes = self._codes(code)
        self.assertIn("HARDCODED_SECRET", codes)
        self.assertIn("DEBUG_ENABLED", codes)
        self.assertNotIn("PYTHON_SYNTAX_ERROR", codes)

    def test_hardcoded_password_and_token_assignments(self):
        self.assertIn("HARDCODED_SECRET", self._codes('password = "admin123"'))
        self.assertIn("HARDCODED_SECRET", self._codes('API_KEY = "abc123xyz"'))
        self.assertIn("HARDCODED_SECRET", self._codes('config = {"token": "abc123"}'))

    def test_secret_read_from_environment_or_input_is_not_flagged(self):
        code = (
            "import os\n"
            "SECRET_KEY = os.environ['SECRET_KEY']\n"
            "senha = input('Digite sua senha: ')\n"
            "if senha == 'x':\n"
            "    pass\n"
            "password = PasswordField('Senha')\n"
        )
        self.assertEqual(self._codes(code), [])

    def test_dangerous_calls(self):
        for code in ("eval(dado)", "exec(texto)", "os.system('ls')",
                     "subprocess.run(cmd, shell=True)", "pickle.loads(b)"):
            with self.subTest(code=code):
                self.assertIn("DANGEROUS_CALL", self._codes(code))
        self.assertNotIn("DANGEROUS_CALL", self._codes("model.evaluate(x)\nliteral_eval(x)"))

    def test_python_syntax_error_is_detected_without_running(self):
        self.assertIn("PYTHON_SYNTAX_ERROR", self._codes("def soma(a, b)\n    return a + b"))
        # compile() never runs the code: this would raise if executed.
        self.assertEqual(self._codes("raise SystemExit('nao executar')"), [])

    def test_non_python_block_skips_syntax_check(self):
        self.assertNotIn("PYTHON_SYNTAX_ERROR", self._codes("const x = ;", lang="js"))

    def test_security_checks_only_apply_to_software_engineer(self):
        response = "```python\napp.run(debug=True)\n```"
        self.assertNotIn("DEBUG_ENABLED", check_quality("ui_ux_designer", "x", response))


class IssueLinesTests(unittest.TestCase):
    def test_debug_line_gets_false_rewrite(self):
        response = "```python\nif __name__ == '__main__':\n    app.run(debug=True)\n```"
        self.assertEqual(
            issue_lines(response, ["DEBUG_ENABLED"]),
            [("DEBUG_ENABLED", "app.run(debug=True)", "app.run(debug=False)")],
        )

    def test_secret_line_gets_environment_rewrite(self):
        response = "app.config['SECRET_KEY'] = 'seu_chave_secreta'"
        [(code, line, fixed)] = issue_lines(response, ["HARDCODED_SECRET"])
        self.assertEqual(code, "HARDCODED_SECRET")
        self.assertEqual(fixed, "app.config['SECRET_KEY'] = os.environ.get(\"SECRET_KEY\")")
        self.assertEqual(check_quality("software_engineer", "x", f"```python\n{fixed}\n```"), [])

    def test_dangerous_call_has_no_automatic_rewrite(self):
        self.assertEqual(
            issue_lines("resultado = eval(dado)", ["DANGEROUS_CALL"]),
            [("DANGEROUS_CALL", "resultado = eval(dado)", None)],
        )

    def test_only_requested_codes_and_no_comment_lines(self):
        response = "# app.run(debug=True)\npassword = 'admin123'\napp.run(debug=True)"
        self.assertEqual(
            issue_lines(response, ["DEBUG_ENABLED"]),
            [("DEBUG_ENABLED", "app.run(debug=True)", "app.run(debug=False)")],
        )
        self.assertEqual(issue_lines(response, ["ECHOED_INPUT"]), [])


if __name__ == "__main__":
    unittest.main()
