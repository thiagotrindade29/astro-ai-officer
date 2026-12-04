import unittest

from app.core.quality_checks import check_quality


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


if __name__ == "__main__":
    unittest.main()
