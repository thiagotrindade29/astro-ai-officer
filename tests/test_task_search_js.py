"""Runs the panel's task search module (app/static/task_search.js) with node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "app" / "static" / "task_search.js"
NODE = shutil.which("node")

TASKS = [
    {"id": 12, "title": "Validar CPF", "description": "Implementar função que valida CPF"},
    {"id": 45, "title": "Funcao quadrado mais um", "description": "retorna n*n + 1"},
    {"id": 7, "title": "Somar 12 itens", "description": "Soma de lista"},
]

CASES = [
    ("", [12, 45, 7]),
    ("   ", [12, 45, 7]),
    ("cpf", [12]),
    ("FUNÇÃO", [12, 45]),
    ("funcao valida", [12]),
    ("funcao inexistente", []),
    ("#12", [12]),
    ("#4", []),
    ("12", [12, 7]),
    ("45", [45]),
    ("#45 quadrado", [45]),
    ("#45 cpf", []),
]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_matches_search_cases():
    script = (
        f"import({json.dumps(MODULE.as_uri())}).then(({{ matchesSearch }}) => {{"
        f"const tasks = {json.dumps(TASKS)}; const cases = {json.dumps(CASES)};"
        "console.log(JSON.stringify(cases.map(([q]) => tasks.filter((t) => matchesSearch(t, q)).map((t) => t.id))));"
        "});"
    )
    completed = subprocess.run([NODE, "--input-type=module", "-e", script],
                               capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    results = json.loads(completed.stdout)
    for (query, expected), got in zip(CASES, results):
        assert got == expected, query
