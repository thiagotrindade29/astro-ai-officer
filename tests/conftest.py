import pytest


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path, monkeypatch):
    """Tests never write into the real workspace/ folder."""
    monkeypatch.setenv("ASTRO_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("ASTRO_SANDBOX_RESULTS_DIR", str(tmp_path / "sandbox_results"))
    monkeypatch.delenv("ASTRO_SANDBOX_TESTS", raising=False)
    monkeypatch.setenv("ASTRO_LOG_DIR", "")  # no logs/astro.log from tests
    monkeypatch.delenv("ASTRO_API_TOKEN", raising=False)  # test_auth sets its own


@pytest.fixture(autouse=True)
def _ai_provider_ready(monkeypatch):
    """Orchestration tests fake the agents: never wait for a real Ollama (S6-18)."""
    from app.core import orchestrator

    monkeypatch.setattr(orchestrator, "check_ai_provider",
                        lambda force=False, model=None, **_: {"provider": "test", "status": "ready",
                                             "model": None, "message": ""})
