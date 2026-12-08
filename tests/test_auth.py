import importlib
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core import auth
from app.memory import storage

TOKEN = "s3gredo-de-teste-123"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    storage.initialize_database()
    main = importlib.import_module("app.main")
    return TestClient(main.app)


def test_without_token_configured_everything_is_open(client, monkeypatch):
    monkeypatch.delenv("ASTRO_API_TOKEN", raising=False)
    assert client.get("/tasks").status_code == 200
    assert client.post("/tasks", json={"title": "Nova", "description": "Sem token"}).status_code == 200


def test_data_routes_need_the_bearer_token(client, monkeypatch):
    monkeypatch.setenv("ASTRO_API_TOKEN", TOKEN)
    with patch.object(auth.logger, "warning") as warning:
        for method, path in (("GET", "/tasks"), ("POST", "/tasks"), ("GET", "/agents"),
                             ("GET", "/executions"), ("GET", "/dashboard/overview"),
                             ("GET", "/health/ai"), ("GET", "/health/sandbox"),
                             ("POST", "/tasks/1/cancel"), ("GET", "/tasks/1/report")):
            response = client.request(method, path)
            assert response.status_code == 401, path
            assert response.json()["detail"]["code"] == "auth_required"
            assert response.headers["www-authenticate"] == "Bearer"
    logged = [c.args for c in warning.call_args_list]
    assert ("auth_rejected method=%s path=%s client=%s", "GET", "/tasks", "testclient") in logged
    assert all(TOKEN not in str(args) for args in logged)


def test_wrong_or_malformed_token_is_rejected(client, monkeypatch):
    monkeypatch.setenv("ASTRO_API_TOKEN", TOKEN)
    for header in (f"Bearer {TOKEN}x", "Bearer ", TOKEN, f"Basic {TOKEN}", f"bearer{TOKEN}"):
        assert client.get("/tasks", headers={"Authorization": header}).status_code == 401, header


def test_right_token_works(client, monkeypatch):
    monkeypatch.setenv("ASTRO_API_TOKEN", TOKEN)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    created = client.post("/tasks", json={"title": "Com token", "description": "Criada"},
                          headers=headers)
    assert created.status_code == 200
    assert client.get("/tasks", headers={"Authorization": f"bearer {TOKEN}"}).status_code == 200


def test_panel_files_health_and_docs_stay_open(client, monkeypatch):
    monkeypatch.setenv("ASTRO_API_TOKEN", TOKEN)
    for path in ("/dashboard-ui/", "/dashboard-ui/api.js", "/dashboard-ui/dashboard.js",
                 "/health", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 200, path
    assert client.get("/", headers={"Accept": "application/json"}).status_code == 200
    page = client.get("/dashboard-ui/").text
    assert 'id="token-dialog"' in page and 'id="token-input"' in page


def test_open_path_rules():
    assert auth.is_open_path("/dashboard-ui/styles.css")
    assert not auth.is_open_path("/dashboard/overview")
    assert not auth.is_open_path("/health/ai")
    assert not auth.is_open_path("/tasks")
