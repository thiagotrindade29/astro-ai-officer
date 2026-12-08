"""One Markdown file with what an orchestration produced, for sharing or archiving."""

import re
from datetime import datetime

from app.core.code_artifacts import extract_code_block
from app.memory.storage import get_executions, get_task, get_task_plan

_LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "typescript", ".html": "html",
              ".css": "css", ".json": "json", ".sql": "sql", ".sh": "bash", ".yaml": "yaml"}


def _fenced(text, language=""):
    """Code fence longer than any backtick run inside, so the content cannot break out."""
    text = str(text or "").rstrip("\n")
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def _duration(execution):
    try:
        started = datetime.fromisoformat(execution["started_at"])
        finished = datetime.fromisoformat(execution["finished_at"])
    except (TypeError, ValueError):
        return "—"
    seconds = (finished - started).total_seconds()
    return f"{int(seconds // 60)}m {int(seconds % 60):02d}s" if seconds >= 60 else f"{seconds:.0f}s"


def _cell(value):
    return str(value if value not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")


def _latest(executions, agent_id):
    for execution in executions:  # newest first
        if execution["agent_id"] == agent_id and execution["status"] == "completed":
            return execution
    return None


def final_code(task_id):
    """S6-29: the code a task produced (latest engineer run of the active plan).

    None when the task does not exist; {"code": None, ...} when there is no code block.
    """
    task = get_task(task_id)
    if task is None:
        return None
    plan = get_task_plan(task_id)
    executions = get_executions(task_id=task_id, limit=None)
    current = [e for e in executions if plan and e.get("plan_id") == plan["plan_id"]] or executions
    engineer = _latest(current, "software_engineer")
    block = extract_code_block(engineer.get("output")) if engineer else None
    if not block:
        return {"task_id": task_id, "code": None, "language": None, "extension": None,
                "filename": None, "execution_id": engineer["id"] if engineer else None,
                "model": engineer.get("model") if engineer else None, "pytest": None}
    extension, code = block
    return {
        "task_id": task_id,
        "code": code,
        "language": _LANGUAGES.get(extension),
        "extension": extension,
        "filename": f"task_{task_id}{extension}",
        "execution_id": engineer["id"],
        "model": engineer.get("model"),
        "pytest": ({"status": engineer["sandbox_status"],
                    "summary": engineer.get("sandbox_summary")}
                   if engineer.get("sandbox_status") else None),
    }


def build_task_report(task_id):
    """Markdown report of a task, or None when the task does not exist."""
    task = get_task(task_id)
    if task is None:
        return None
    plan = get_task_plan(task_id)
    executions = get_executions(task_id=task_id, limit=None)
    current = [e for e in executions if plan and e.get("plan_id") == plan["plan_id"]] or executions

    lines = [f"# Tarefa #{task['id']}: {task['title']}", ""]
    lines.append(f"- **Status:** {task['status']}")
    lines.append(f"- **Criada:** {task['created_at']} · **Atualizada:** {task['updated_at']}")
    if task.get("needs_human_reason"):
        lines.append(f"- **Precisa de revisão humana:** {task['needs_human_reason']}")
    if task.get("human_review"):
        note = f" · “{task['human_review_note']}”" if task.get("human_review_note") else ""
        lines.append(f"- **Revisão humana:** {task['human_review']} em "
                     f"{task.get('human_reviewed_at') or '—'}{note}")
    lines += ["", "## Descrição", "", task["description"], "", "## Plano", ""]
    if plan:
        lines.append(f"Plano #{plan['plan_id']} ({plan['status']}): "
                     f"{' → '.join(plan.get('execution_order') or [])}")
        if plan.get("objective"):
            lines += ["", f"**Objetivo:** {plan['objective']}"]
        if plan.get("reasoning_summary"):
            lines += ["", plan["reasoning_summary"]]
    else:
        lines.append("Sem plano ainda.")

    engineer = _latest(current, "software_engineer")
    lines += ["", "## Código final", ""]
    if engineer:
        block = extract_code_block(engineer.get("output"))
        if block:
            extension, code = block
            lines.append(_fenced(code, _LANGUAGES.get(extension, "")))
        else:
            lines.append(_fenced(engineer.get("output")))
        lines += ["", f"Execução #{engineer['id']} do software_engineer."]
        if engineer.get("sandbox_status"):
            lines += ["", "### Testes (pytest no sandbox)", "",
                      f"**{engineer['sandbox_status']}**: {engineer.get('sandbox_summary') or ''}"]
            if engineer.get("sandbox_output"):
                lines += ["", _fenced(engineer["sandbox_output"])]
    else:
        lines.append("Nenhum código gerado.")

    qa = _latest(current, "qa_engineer")
    lines += ["", "## Relatório do QA", ""]
    lines.append(_fenced(qa["output"], "markdown") if qa else "Sem relatório do QA.")

    lines += ["", "## Execuções", "",
              "| # | Agente | Status | Início | Duração | Pytest | Falha |",
              "|---|---|---|---|---|---|---|"]
    for execution in reversed(executions):
        failure = execution.get("failure_code") or execution.get("error")
        lines.append("| " + " | ".join(_cell(value) for value in (
            execution["id"], execution["agent_id"], execution["status"],
            execution["started_at"], _duration(execution),
            execution.get("sandbox_summary") or execution.get("sandbox_status"),
            failure)) + " |")
    if not executions:
        lines.append("| — | — | — | — | — | — | — |")
    lines += ["", "_Gerado pelo Astro AI Office._", ""]
    return "\n".join(lines)
