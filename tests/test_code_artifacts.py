import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import code_artifacts
from app.core.code_artifacts import extract_code_block, save_engineer_code


class CodeArtifactsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        patcher = patch.dict(os.environ, {"ASTRO_WORKSPACE_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_saves_first_block_with_fixed_name_and_extension(self):
        response = "Segue:\n```html\n<form></form>\n```\n```python\nprint(1)\n```"
        path = save_engineer_code(7, response)
        self.assertEqual(path, self.root / "task_7" / "engenheiro.html")
        self.assertEqual(path.read_text(encoding="utf-8"), "<form></form>\n")

    def test_unknown_or_missing_language_uses_txt(self):
        path = save_engineer_code(1, "```\nabc\n```")
        self.assertEqual(path.name, "engenheiro.txt")
        path = save_engineer_code(2, "```cobol\nabc\n```")
        self.assertEqual(path.name, "engenheiro.txt")

    def test_never_overwrites_existing_file(self):
        first = save_engineer_code(3, "```py\nprint(1)\n```")
        second = save_engineer_code(3, "```py\nprint(2)\n```")
        self.assertEqual(first.name, "engenheiro.py")
        self.assertEqual(second.name, "engenheiro_2.py")
        self.assertEqual(first.read_text(encoding="utf-8"), "print(1)\n")
        self.assertEqual(second.read_text(encoding="utf-8"), "print(2)\n")

    def test_no_code_block_saves_nothing(self):
        self.assertIsNone(save_engineer_code(4, "Sem código aqui."))
        self.assertIsNone(save_engineer_code(4, "```\n   \n```"))
        self.assertFalse((self.root / "task_4").exists())

    def test_rejects_invalid_task_ids(self):
        for bad in ("../x", "1", 0, -1, None, True, 1.5):
            with self.assertRaises(ValueError):
                save_engineer_code(bad, "```py\nx\n```")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_does_not_execute_code(self):
        marker = self.root / "executed"
        code = f"```python\nopen({str(marker)!r}, 'w').close()\n```"
        save_engineer_code(5, code)
        self.assertFalse(marker.exists())

    def test_extract_supports_tilde_fences(self):
        self.assertEqual(extract_code_block("~~~js\nx()\n~~~"), (".js", "x()\n"))

    def test_module_has_no_execution_helpers(self):
        for name in ("subprocess", "exec", "eval"):
            self.assertFalse(hasattr(code_artifacts, name))


if __name__ == "__main__":
    unittest.main()
