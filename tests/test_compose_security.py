import re
import unittest
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


class ComposeSecurityTests(unittest.TestCase):
    def setUp(self):
        self.text = COMPOSE.read_text(encoding="utf-8")

    def test_panel_port_is_published_on_localhost_by_default(self):
        ports = re.findall(r'^\s*-\s*"([^"]*:8000)"\s*$', self.text, re.MULTILINE)
        self.assertEqual(ports, ["${ASTRO_BIND_ADDRESS:-127.0.0.1}:8000:8000"])

    def test_sandbox_stays_isolated(self):
        sandbox = self.text.split("astro-sandbox:", 1)[1]
        for setting in ("network_mode: none", "read_only: true", "- ALL",
                        "no-new-privileges:true", "/workspace:ro"):
            self.assertIn(setting, sandbox)
        self.assertNotIn("env_file", sandbox)


if __name__ == "__main__":
    unittest.main()
