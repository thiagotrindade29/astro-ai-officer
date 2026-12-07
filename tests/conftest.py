import pytest


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path, monkeypatch):
    """Tests never write into the real workspace/ folder."""
    monkeypatch.setenv("ASTRO_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("ASTRO_SANDBOX_RESULTS_DIR", str(tmp_path / "sandbox_results"))
    monkeypatch.delenv("ASTRO_SANDBOX_TESTS", raising=False)
