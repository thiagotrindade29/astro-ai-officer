
from datetime import datetime, timezone
import logging
import os
import threading

from app.memory.storage import (
    claim_task_and_start_plan,
    create_task,
    get_task,
    get_executions,
    save_execution_sandbox_result,
    set_execution_output,
    review_task_needs_human,
    save_task_plan,
    set_task_needs_human,
    fail_execution_and_task_plan,
    transition_task_and_plan_status,
)
from app.agents.runner import run_agent
from app.agents.errors import ExecutionFailure
from app.core.decision_engine import NEEDS_HUMAN, STOP, decide
from app.core.planner import create_execution_plan
from app.core.code_artifacts import save_engineer_code
from app.core.quality_checks import check_quality, issue_lines
from app.core.sandbox_tests import run_sandbox_project_tests, run_sandbox_tests
from app.core.projects import (
    PROJECT_ANSWER_FORMAT, apply_project_changes, build_baseline, effective_model,
    project_context, runnable_test_file,
    project_limits, CHARS_PER_TOKEN, HOSTED_PROVIDERS, provider_override, task_provider,
)
from app.providers.health import check_ai_provider


logger = logging.getLogger(__name__)


def _ollama_correction_enabled():
    return os.getenv("OLLAMA_CORRECTION_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _correction_input(task, previous_response, warning_codes):
    descriptions = {
        "ECHOED_INPUT": "Não repita o pedido; apresente a implementação solicitada.",
        "MISSING_CODE_BLOCK": "Entregue o código dentro de um único bloco de código completo.",
        "HTML_INPUT_WITHOUT_FORM": "Coloque os campos de e-mail, senha e texto dentro de um <form>.",
        "HTML_INPUT_WITHOUT_LABEL": "Associe cada campo visível a um rótulo acessível.",
        "PYTHON_SYNTAX_ERROR": "Corrija o erro de sintaxe do código Python.",
        "HARDCODED_SECRET": "Não deixe senha, token ou chave fixos no código; leia de variável de ambiente com os.environ.get (e importe os).",
        "DEBUG_ENABLED": "Não ligue o modo debug no código entregue (nem em comentários).",
        "DANGEROUS_CALL": "Não use eval, exec, os.system, shell=True nem pickle.loads.",
    }
    problems = "\n".join(
        f"- {descriptions[code]}" for code in warning_codes if code in descriptions
    )
    replacements = []
    for _code, line, fixed in issue_lines(previous_response, warning_codes):
        if fixed and fixed != line:
            replacements.append(f"- Troque: {line}\n  Por: {fixed}")
        else:
            replacements.append(f"- Reescreva sem esta chamada: {line}")
    lines_section = (
        "Linhas que precisam mudar (use exatamente a versão corrigida):\n"
        + "\n".join(replacements) + "\n\n"
        if replacements else ""
    )
    return (
        f"Título: {task['title']}\n\n"
        f"Descrição: {task['description']}\n\n"
        f"Resposta anterior do engenheiro:\n{previous_response}\n\n"
        f"Problemas encontrados:\n{problems}\n\n"
        f"{lines_section}"
        + (
            "Corrija os problemas. " + PROJECT_ANSWER_FORMAT
            if task.get("project") else
            "Corrija os problemas e devolva o código completo dentro de um único bloco de código."
        )
    )


def _execution_id_for_result(task_id, result):
    execution_id = result.get("execution_id")
    if execution_id is not None:
        return execution_id
    matching = next(
        (item for item in get_executions(task_id=task_id)
         if item["agent_id"] == result["agent_id"]),
        None,
    )
    return matching["id"] if matching else "none"


def _log_correction(task_id, execution_id, outcome, before, after):
    try:
        logger.warning(
            "ollama_correction task_id=%s execution_id=%s result=%s "
            "codes_before=%s codes_after=%s",
            task_id, execution_id, outcome,
            ",".join(before), ",".join(after),
        )
    except Exception:
        pass


_pytest_lock = threading.Lock()
_pytest_running = {}   # task_id -> started_at (ISO) while waiting for the sandbox


def pytest_phases():
    """{task_id: started_at} for tasks waiting for the sandbox pytest now."""
    with _pytest_lock:
        return dict(_pytest_running)


def _agent_options(task):
    """model (and, for a project task, larger limits) for every agent call (S7-04)."""
    options = {"model": effective_model(task)}
    if task.get("project"):
        options["limits"] = project_limits()
    if provider_override(task):
        options["provider"] = provider_override(task)  # S7-05
    return options


def _checks_and_corrects(task):
    """Quality checks and correction rounds: on Ollama, and on any real provider for a
    project task (S7-05/S7-06: project tasks on OpenAI or Claude also get the pytest correction)."""
    provider = task_provider(task)
    return provider == "ollama" or (bool(task.get("project")) and provider in HOSTED_PROVIDERS)


def _provider_kwargs(task):
    """{"provider": ...} only when a project task overrides AI_PROVIDER (S7-05)."""
    override = provider_override(task)
    return {"provider": override} if override else {}


def _apply_project_answer(task_id, project, response):
    """Apply a project task's `### FILE:` blocks to a copy of the project (S7-01) and run
    the project's own pytest suite on that copy in the sandbox (S7-03).

    Never raises. Returns the sandbox result, or None (sandbox off / nothing applied).
    """
    try:
        applied = apply_project_changes(task_id, project, response)
    except Exception:
        logger.warning("project_changes_failed task_id=%s project=%s", task_id, project)
        return None
    if applied is None:
        logger.warning("project_changes_missing task_id=%s project=%s", task_id, project)
        return None
    # The latest copy is the one that counts (a pytest correction writes a new one).
    _last_applied[task_id] = applied
    with _pytest_lock:
        _pytest_running[task_id] = datetime.now(timezone.utc).isoformat()
    try:
        return run_sandbox_project_tests(task_id, applied["dir"])
    except Exception:
        logger.warning("sandbox_tests_failed task_id=%s", task_id)
        return None
    finally:
        with _pytest_lock:
            _pytest_running.pop(task_id, None)


_last_applied = {}  # task_id -> the last apply_project_changes result of this run


def _tests_changed_decision(task_id):
    """NEEDS_HUMAN when the last applied copy changed or removed lines of existing tests
    (S7-09): a passing suite proves nothing if the engineer rewrote the tests. Never raises.

    Returns {"decision", "code", "reason"} or None.
    """
    changed = (_last_applied.get(task_id) or {}).get("tests_changed")
    if not changed:
        return None
    code = "PROJECT_TESTS_CHANGED"
    try:
        decision, reason = decide("quality", code)
    except Exception:
        decision, reason = NEEDS_HUMAN, "Decision could not be evaluated."
    files = ", ".join(f"{path} ({count} linha{'s' if count > 1 else ''})"
                      for path, count in changed.items())
    reason = f"{reason} Testes alterados: {files}."
    try:
        set_task_needs_human(task_id, reason)
    except Exception:
        logger.warning("needs_human_save_failed task_id=%s", task_id)
    logger.warning("quality_decision task_id=%s code=%s decision=%s files=%s",
                   task_id, code, decision, ",".join(changed))
    return {"decision": decision, "code": code, "reason": reason}


def _baseline_decision(task_id, task, executions):
    """S7-10: run the task's new or changed test files on the ORIGINAL project. If they all
    pass there too, they do not detect the change: NEEDS_HUMAN. Only after the final copy
    passed its suite. Never raises.

    Returns {"decision", "code", "reason"} or None.
    """
    try:
        applied = _last_applied.get(task_id)
        engineer = next(
            (item for item in reversed(executions)
             if item["agent_id"] == "software_engineer" and item.get("sandbox_tests")),
            None,
        )
        if (not applied or not task.get("project") or engineer is None
                or engineer["sandbox_tests"].get("status") != "passed"):
            return None
        touched = applied.get("tests_touched") or []
        runnable = [path for path in touched if runnable_test_file(path)]
        if not runnable:
            return None
        baseline = build_baseline(task_id, task["project"], applied["dir"], touched)
        result = run_sandbox_project_tests(task_id, baseline, tests=runnable)
    except Exception:
        logger.warning("baseline_tests_failed task_id=%s", task_id)
        return None
    status = (result or {}).get("status")
    logger.warning("baseline_tests task_id=%s files=%s status=%s summary=%s", task_id,
                   ",".join(runnable), status, (result or {}).get("summary", ""))
    if status != "passed":
        return None  # failed/error on the original: the new tests do see the change
    code = "PROJECT_TESTS_NOT_COVERING"
    try:
        decision, reason = decide("quality", code)
    except Exception:
        decision, reason = NEEDS_HUMAN, "Decision could not be evaluated."
    reason = f"{reason} Arquivos: {', '.join(runnable)}."
    try:
        set_task_needs_human(task_id, reason)
    except Exception:
        logger.warning("needs_human_save_failed task_id=%s", task_id)
    logger.warning("quality_decision task_id=%s code=%s decision=%s", task_id, code, decision)
    return {"decision": decision, "code": code, "reason": reason}


def _save_and_test_code(task_id, response):
    """Save the engineer's code and run pytest in the sandbox. Never raises."""
    saved_path = None
    try:
        saved_path = save_engineer_code(task_id, response)
    except Exception:
        # Saving code is best effort and cannot affect orchestration.
        logger.warning("code_save_failed task_id=%s", task_id)
    with _pytest_lock:
        _pytest_running[task_id] = datetime.now(timezone.utc).isoformat()
    try:
        return run_sandbox_tests(task_id, saved_path)
    except Exception:
        # Sandbox tests are advisory and cannot affect orchestration.
        logger.warning("sandbox_tests_failed task_id=%s", task_id)
        return None
    finally:
        with _pytest_lock:
            _pytest_running.pop(task_id, None)


def _record_sandbox_result(execution_id, sandbox_result):
    """Persist the pytest result on the execution that wrote the code. Never raises."""
    if not isinstance(sandbox_result, dict):
        return
    try:
        save_execution_sandbox_result(
            execution_id,
            sandbox_result.get("status"),
            sandbox_result.get("summary"),
            sandbox_result.get("output"),
        )
    except Exception:
        logger.warning("sandbox_result_save_failed execution_id=%s", execution_id)


def _needs_pytest_correction(sandbox_result):
    """Failed, missing or too slow tests, or a pytest error with output (import error)."""
    if not isinstance(sandbox_result, dict):
        return False
    status = sandbox_result.get("status")
    return status in {"failed", "no_tests", "timeout"} or (
        status == "error" and bool(str(sandbox_result.get("output") or "").strip())
    )


def _project_pytest_correction_input(task, previous_response, sandbox_result):
    """Correction prompt when the project's own suite fails on the changed copy (S7-03)."""
    status = sandbox_result.get("status")
    if status == "no_tests":
        problem = ("O projeto não tem testes pytest. Crie tests/test_<assunto>.py com 2 ou 3 "
                   "testes do comportamento pedido, sem rede nem input().")
    elif status == "timeout":
        problem = ("A suíte pytest do projeto passou do tempo limite e foi interrompida. "
                   "Procure laço sem fim, espera longa, rede ou leitura de arquivo grande "
                   "nos testes.")
    else:
        summary = sandbox_result.get("summary") or status
        output = str(sandbox_result.get("output") or "").strip()
        problem = (
            f"A suíte pytest do projeto falhou com a sua mudança ({summary}).\n"
            f"Saída do pytest:\n{output}\n\n"
            "Veja se o erro está no seu código, num teste novo ou num teste antigo que a sua "
            "mudança quebrou. Não apague nem enfraqueça testes que já existiam."
        )
    project = _project_section(task, "software_engineer") or PROJECT_ANSWER_FORMAT
    return (
        f"Título: {task['title']}\n\n"
        f"Descrição: {task['description']}\n\n"
        f"Resposta anterior do engenheiro:\n{previous_response}\n\n"
        f"{problem}\n\n{project}\n\n"
        "Devolva de novo TODOS os arquivos que mudam em relação ao projeto acima, "
        "não só os desta correção."
    )


def _pytest_correction_input(task, previous_response, sandbox_result):
    if task.get("project"):
        return _project_pytest_correction_input(task, previous_response, sandbox_result)
    if sandbox_result.get("status") == "no_tests":
        return (
            f"Título: {task['title']}\n\n"
            f"Descrição: {task['description']}\n\n"
            f"Resposta anterior do engenheiro:\n{previous_response}\n\n"
            "Seu código Python não tem testes pytest.\n\n"
            "Inclua no mesmo bloco 2 ou 3 funções def test_... que verifiquem o "
            "comportamento pedido, sem chamar input() nem rede. "
            "Devolva o código completo, com os testes, dentro de um único bloco de código."
        )
    if sandbox_result.get("status") == "timeout":
        return (
            f"Título: {task['title']}\n\n"
            f"Descrição: {task['description']}\n\n"
            f"Resposta anterior do engenheiro:\n{previous_response}\n\n"
            "Os testes pytest do seu código passaram do tempo limite e foram interrompidos.\n\n"
            "Procure laço sem fim, espera longa ou exemplo gerado por sorteio/tentativa. "
            "Calcule os exemplos de teste diretamente (por exemplo, os dígitos verificadores "
            "de um CPF), sem random nem while True. Mantenha 2 ou 3 testes pytest. "
            "Devolva o código completo, com os testes, dentro de um único bloco de código."
        )
    summary = sandbox_result.get("summary") or sandbox_result.get("status")
    output = str(sandbox_result.get("output") or "").strip()
    return (
        f"Título: {task['title']}\n\n"
        f"Descrição: {task['description']}\n\n"
        f"Resposta anterior do engenheiro:\n{previous_response}\n\n"
        f"Os testes pytest do seu código falharam ({summary}).\n"
        f"Saída do pytest:\n{output}\n\n"
        "Primeiro veja se o erro está no código ou no valor esperado do teste. "
        "Se o código estiver errado, corrija o código. Se um exemplo do teste estiver "
        "errado (por exemplo, um CPF ou data inventado), troque-o por um exemplo gerado "
        "com o próprio cálculo, sem remover a verificação. "
        "Não apague nem enfraqueça os testes que estão corretos. "
        "Devolva o código completo, com os testes, dentro de um único bloco de código."
    )


def _pytest_correction(task_id, plan_id, task, agent_input, result, sandbox_result):
    """One engineer correction round driven by pytest output.

    The correction is adopted only when its own pytest run passes and it adds no
    new quality warning. Any error keeps the original result.
    """
    status_before = sandbox_result.get("status")
    status_after = "none"
    correction_id = "none"
    try:
        correction = run_agent(
            agent_id="software_engineer",
            task=_pytest_correction_input(task, result["response"], sandbox_result),
            task_id=task_id,
            plan_id=plan_id,
            orchestration=False,
            **_agent_options(task),
        )
        correction_id = _execution_id_for_result(task_id, correction)
        after = (
            _apply_project_answer(task_id, task["project"], correction["response"])
            if task.get("project")
            else _save_and_test_code(task_id, correction["response"])
        )
        _record_sandbox_result(correction_id, after)
        status_after = (after or {}).get("status") or "none"
        before_codes = set(check_quality("software_engineer", agent_input, result["response"]))
        after_codes = set(check_quality("software_engineer", agent_input, correction["response"]))
        if status_after == "passed" and after_codes.issubset(before_codes):
            result = {
                **result,
                "response": correction["response"],
                "execution_id": correction_id,
                "sandbox_tests": after,
            }
            outcome = "adotada"
        else:
            outcome = "descartada"
    except Exception as correction_error:
        correction_id = getattr(correction_error, "execution_id", None) or correction_id
        outcome = "falhou"
    try:
        logger.warning(
            "sandbox_correction task_id=%s execution_id=%s result=%s "
            "status_before=%s status_after=%s",
            task_id, correction_id, outcome, status_before, status_after,
        )
    except Exception:
        pass
    return result


class TaskNotFoundError(Exception):
    pass


class TaskNotEligibleError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Task cannot be orchestrated from status '{status}'")


class TaskStatusPersistenceError(Exception):
    def __init__(
        self, message, original_failure=None, code="TASK_STATUS_UPDATE_FAILED"
    ):
        self.original_failure = original_failure
        self.category = "persistence"
        self.code = code
        super().__init__(message)


class AgentExecutionFailure(Exception):
    def __init__(
        self, agent_id, message, completed_executions, plan,
        category="agent_execution", code="AGENT_UNEXPECTED_ERROR",
    ):
        self.agent_id = agent_id
        self.message = message
        self.completed_executions = completed_executions
        self.plan = plan
        self.category = category
        self.code = code
        super().__init__(message)


ROLE_CONTEXTS = {
    "ui_ux_designer": "Analise requisitos, usuários, fluxos e critérios de UX/UI. Entregue recomendações de interface e acessibilidade.",
    "software_engineer": "Com base na tarefa e no contexto anterior, proponha arquitetura e implementação técnica concreta.",
    "qa_engineer": "Com base na tarefa e nas análises anteriores, defina validações, casos de teste e riscos de qualidade.",
}


_SANDBOX_OUTPUT_LIMIT = 800


def _sandbox_summary(sandbox_result):
    """Keep only what QA and the API need: status, summary, short pytest output."""
    output = str(sandbox_result.get("output") or "").strip()
    return {
        "status": str(sandbox_result.get("status") or "unavailable"),
        "summary": str(sandbox_result.get("summary") or ""),
        "output": output[-_SANDBOX_OUTPUT_LIMIT:],
    }


def _sandbox_section(sandbox_tests):
    status = sandbox_tests.get("status")
    summary = sandbox_tests.get("summary") or status
    section = (
        "Resultado do pytest (executado de verdade no sandbox isolado):\n"
        f"Status: {status}\nResumo: {summary}"
    )
    if status != "passed" and sandbox_tests.get("output"):
        section += f"\nSaída do pytest:\n{sandbox_tests['output']}"
    return section


_SANDBOX_DECISION_CODES = {
    "failed": "SANDBOX_TESTS_FAILED",
    "error": "SANDBOX_TESTS_FAILED",
    "timeout": "SANDBOX_TIMEOUT",
    "no_tests": "SANDBOX_NO_TESTS",
}


def _sandbox_decision(task_id, executions):
    """NEEDS_HUMAN when the engineer code sent to QA still fails pytest. Never raises.

    Returns {"decision", "code", "reason"} or None.
    """
    try:
        engineer = next(
            (item for item in reversed(executions)
             if item["agent_id"] == "software_engineer" and item.get("sandbox_tests")),
            None,
        )
        if engineer is None:
            return None
        code = _SANDBOX_DECISION_CODES.get(engineer["sandbox_tests"].get("status"))
        if code is None:
            return None
        try:
            decision, reason = decide("quality", code)
        except Exception:
            decision, reason = NEEDS_HUMAN, "Decision could not be evaluated."
    except Exception:
        return None
    try:
        set_task_needs_human(task_id, reason)
    except Exception:
        logger.warning("needs_human_save_failed task_id=%s", task_id)
    try:
        logger.warning(
            "quality_decision task_id=%s execution_id=%s code=%s decision=%s reason=%s",
            task_id, engineer.get("execution_id") or "none", code, decision, reason,
        )
    except Exception:
        pass
    return {"decision": decision, "code": code, "reason": reason}


_PYTEST_REPORT_PREFIX = "Testes automáticos (pytest no sandbox):"


def _stamp_qa_report(task_id, result, prior_executions):
    """Put the real pytest result at the top of the QA report, without the model.

    Any line where the model wrote its own version is replaced. The stamped report
    is also stored as the QA execution output. Never raises.
    """
    try:
        tested = next(
            (item for item in reversed(prior_executions)
             if item["agent_id"] == "software_engineer" and item.get("sandbox_tests")),
            None,
        )
        if tested is None:
            return result
        sandbox = tested["sandbox_tests"]
        status = sandbox.get("status") or "unavailable"
        summary = sandbox.get("summary") or status
        line = f"{_PYTEST_REPORT_PREFIX} {status} ({summary})"
        body = "\n".join(
            text for text in str(result.get("response") or "").splitlines()
            if not text.strip().lower().startswith(_PYTEST_REPORT_PREFIX[:18].lower())
        ).strip()
        stamped = f"{line}\n\n{body}" if body else line
    except Exception:
        return result
    try:
        set_execution_output(_execution_id_for_result(task_id, result), stamped)
    except Exception:
        logger.warning("qa_report_stamp_save_failed task_id=%s", task_id)
    return {**result, "response": stamped}


def _project_section(task, agent_id):
    """Project files + answer format for the engineer of a project task (S7-01)."""
    if agent_id != "software_engineer" or not task.get("project"):
        return None
    try:
        context, included, omitted = project_context(
            task["project"], f"{task['title']} {task['description']}",
        )
    except Exception:
        logger.warning("project_context_failed task_id=%s project=%s",
                       task.get("id"), task["project"])
        return None
    limits = project_limits()
    logger.warning(
        "project_context task_id=%s project=%s files=%s omitted=%s chars=%s "
        "tokens_estimate=%s num_ctx=%s max_tokens=%s model=%s",
        task.get("id"), task["project"], len(included), len(omitted), len(context),
        len(context) // CHARS_PER_TOKEN, limits["num_ctx"], limits["max_tokens"],
        effective_model(task) or "default",
    )
    if omitted:
        logger.warning("project_context_truncated task_id=%s project=%s omitted=%s",
                       task.get("id"), task["project"], ",".join(omitted))
    return (f"{context}\n\n{PROJECT_ANSWER_FORMAT} "
            "Isto substitui a regra de um único bloco de código.")


def _orchestration_input(task, agent_id, responsibility, prior_executions,
                         include_project=True):
    project = _project_section(task, agent_id) if include_project else None
    text = _orchestration_text(task, agent_id, responsibility, prior_executions)
    return f"{text}\n\n{project}" if project else text


def _orchestration_text(task, agent_id, responsibility, prior_executions):
    if task_provider(task) == "ollama":
        sections = [
            f"Título: {task['title']}",
            f"Descrição: {task['description']}",
        ]
        preferred_output = {
            "software_engineer": "ui_ux_designer",
            "qa_engineer": "software_engineer",
        }.get(agent_id)
        previous = next(
            (item for item in reversed(prior_executions)
             if item["agent_id"] == preferred_output),
            None,
        ) if preferred_output else None
        if previous is None and preferred_output and prior_executions:
            previous = prior_executions[-1]
        if previous is not None:
            labels = {
                "ui_ux_designer": "Saída do designer",
                "software_engineer": "Saída do engenheiro",
            }
            label = labels.get(previous["agent_id"], "Saída anterior")
            sections.append(f"{label}:\n{previous['response']}")
            if agent_id == "qa_engineer" and previous.get("sandbox_tests"):
                sections.append(_sandbox_section(previous["sandbox_tests"]))
        return "\n\n".join(sections)

    sections = [
        f"TASK ID: {task['id']}",
        f"TASK TITLE: {task['title']}",
        f"TASK DESCRIPTION:\n{task['description']}",
        f"ORCHESTRATION CONTEXT ({agent_id}):\n{ROLE_CONTEXTS[agent_id]}\n"
        f"PLANNED RESPONSIBILITY: {responsibility}",
    ]
    if prior_executions:
        sections.append("PREVIOUS AGENT OUTPUTS (ordered, complete):")
        for index, item in enumerate(prior_executions, start=1):
            sections.append(
                f"--- BEGIN OUTPUT {index}: {item['agent_id']} ---\n"
                f"{item['response']}\n"
                f"--- END OUTPUT {index}: {item['agent_id']} ---"
            )
    else:
        sections.append("PREVIOUS AGENT OUTPUTS: none; this is the first step.")
    if agent_id == "qa_engineer":
        tested = next(
            (item for item in reversed(prior_executions)
             if item["agent_id"] == "software_engineer" and item.get("sandbox_tests")),
            None,
        )
        if tested is not None:
            sections.append(_sandbox_section(tested["sandbox_tests"]))
    return "\n\n".join(sections)


def _orchestrate_task(task_id):
    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")
    _last_applied.pop(task_id, None)  # left over from a run that failed midway

    plan = create_execution_plan(task)
    now = datetime.now(timezone.utc).isoformat()
    selected_agents = plan["agents"]
    execution_order = [item["agent_id"] for item in selected_agents]

    try:
        persisted_plan = save_task_plan(
            task_id=task_id,
            objective=plan["objective"],
            selected_agents=selected_agents,
            execution_order=execution_order,
            reasoning_summary=plan["reasoning_summary"],
            created_at=now,
            create_revision=False,
        )
    except Exception as error:
        raise TaskStatusPersistenceError(
            "Task plan could not be persisted.", code="PLAN_PERSIST_FAILED"
        ) from error

    if persisted_plan is None:
        current_task = get_task(task_id)
        if current_task is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotEligibleError(current_task["status"])

    plan.update({
        "plan_id": persisted_plan["plan_id"],
        "selected_agents": persisted_plan["selected_agents"],
        "execution_order": persisted_plan["execution_order"],
        "created_at": persisted_plan["created_at"],
        "updated_at": persisted_plan["updated_at"],
    })

    now = datetime.now(timezone.utc).isoformat()
    try:
        claimed, current_task = claim_task_and_start_plan(task_id, now)
    except Exception as error:
        raise TaskStatusPersistenceError(
            "Task and plan could not be started consistently.",
            code="TASK_PLAN_START_FAILED",
        ) from error
    if not claimed:
        if current_task is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotEligibleError(current_task["status"])
    plan["status"] = "executing"
    plan["updated_at"] = now

    executions = []
    for planned_agent in plan["agents"]:
        agent_id = planned_agent["agent_id"]
        try:
            agent_input = _orchestration_input(
                current_task,
                agent_id,
                planned_agent["responsibility"],
                executions,
            )
            result = run_agent(
                agent_id=agent_id,
                task=agent_input,
                task_id=task_id,
                plan_id=plan["plan_id"],
                orchestration=True,
                **_agent_options(current_task),
            )
            # The echo check compares against the task, not the project files
            # the engineer is expected to repeat in full (S7-01).
            quality_input = (
                _orchestration_text(current_task, agent_id,
                                    planned_agent["responsibility"], executions)
                if current_task.get("project") else agent_input
            )
            if _checks_and_corrects(current_task):
                try:
                    warning_codes = check_quality(
                        agent_id, quality_input, result["response"],
                    )
                    if (
                        agent_id == "software_engineer"
                        and warning_codes
                        and _ollama_correction_enabled()
                    ):
                        before_codes = list(warning_codes)
                        correction_id = "none"
                        after_codes = []
                        try:
                            correction_prompt = _correction_input(
                                current_task, result["response"], before_codes,
                            )
                            correction = run_agent(
                                agent_id="software_engineer",
                                task=correction_prompt,
                                task_id=task_id,
                                plan_id=plan["plan_id"],
                                orchestration=False,
                                **_agent_options(current_task),
                            )
                            correction_id = _execution_id_for_result(task_id, correction)
                            after_codes = check_quality(
                                "software_engineer",
                                quality_input,
                                correction["response"],
                            )
                            if (
                                "MISSING_CODE_BLOCK" not in after_codes
                                and len(after_codes) < len(before_codes)
                                and set(after_codes).issubset(before_codes)
                            ):
                                result = {
                                    **result,
                                    "response": correction["response"],
                                    "execution_id": correction_id,
                                }
                                warning_codes = after_codes
                                outcome = "adotada"
                            else:
                                outcome = "descartada"
                        except Exception as correction_error:
                            correction_id = getattr(correction_error, "execution_id", None) or correction_id
                            outcome = "falhou"
                        _log_correction(
                            task_id, correction_id, outcome, before_codes, after_codes,
                        )
                    if warning_codes:
                        execution_id = _execution_id_for_result(task_id, result)
                        logger.warning(
                            "quality_check_warnings task_id=%s execution_id=%s "
                            "agent_id=%s codes=%s",
                            task_id,
                            execution_id,
                            agent_id,
                            ",".join(warning_codes),
                        )
                except Exception:
                    # Quality warnings are advisory and cannot affect orchestration.
                    pass
            if agent_id == "software_engineer":
                sandbox_result = (
                    _apply_project_answer(task_id, current_task["project"], result["response"])
                    if current_task.get("project")
                    else _save_and_test_code(task_id, result["response"])
                )
                if isinstance(sandbox_result, dict):
                    try:
                        engineer_execution_id = _execution_id_for_result(task_id, result)
                    except Exception:
                        engineer_execution_id = None
                    _record_sandbox_result(engineer_execution_id, sandbox_result)
                if isinstance(sandbox_result, dict):
                    result = {**result, "sandbox_tests": sandbox_result}
                if (
                    _needs_pytest_correction(sandbox_result)
                    and _checks_and_corrects(current_task)
                    and _ollama_correction_enabled()
                ):
                    result = _pytest_correction(
                        task_id, plan["plan_id"], current_task, quality_input,
                        result, sandbox_result,
                    )
            if agent_id == "qa_engineer":
                result = _stamp_qa_report(task_id, result, executions)
            execution = {
                "agent_id": result["agent_id"],
                "agent_name": result["agent_name"],
                "provider": result["provider"],
                "model": result["model"],
                "status": result["status"],
                "response": result["response"],
                "execution_id": result.get("execution_id"),
            }
            if isinstance(result.get("sandbox_tests"), dict):
                execution["sandbox_tests"] = _sandbox_summary(result["sandbox_tests"])
            executions.append(execution)
        except Exception as error:
            if isinstance(error, ExecutionFailure):
                category = error.category
                code = error.code
                message = error.safe_message
                execution_id = error.execution_id
            else:
                category = "agent_execution"
                code = "AGENT_UNEXPECTED_ERROR"
                message = "Agent execution failed unexpectedly."
                execution_id = None
            failure = AgentExecutionFailure(
                agent_id, message, executions, plan, category=category, code=code
            )
            try:
                failed_at = datetime.now(timezone.utc).isoformat()
                fail_execution_and_task_plan(
                    task_id=task_id,
                    execution_id=execution_id,
                    failure_category=category,
                    failure_code=code,
                    error=message,
                    updated_at=failed_at,
                )
            except Exception as persistence_error:
                persistence_failure = TaskStatusPersistenceError(
                    f"Agent '{agent_id}' failed and terminal failure state could not be persisted.",
                    original_failure=error,
                    code="TERMINAL_FAILURE_PERSIST_FAILED",
                )
                raise persistence_failure from persistence_error
            plan["status"] = "failed"
            plan["updated_at"] = failed_at
            raise failure from error

    try:
        completed_at = datetime.now(timezone.utc).isoformat()
        updated = transition_task_and_plan_status(task_id, "completed", completed_at)
    except Exception as error:
        raise TaskStatusPersistenceError(
            "All agents completed, but Task completion status could not be persisted.",
            code="TASK_COMPLETION_PERSIST_FAILED",
        ) from error
    if not updated:
        raise TaskStatusPersistenceError(
            "All agents completed, but Task status could not be set to completed.",
            code="TASK_COMPLETION_PERSIST_FAILED",
        )
    plan["status"] = "completed"
    plan["updated_at"] = completed_at

    decision = _sandbox_decision(task_id, executions)
    if decision is None:
        decision = _tests_changed_decision(task_id)
    if decision is None:
        decision = _baseline_decision(task_id, current_task, executions)
    _last_applied.pop(task_id, None)
    if decision is None:
        try:
            # A new run without pytest failures clears any stale flag.
            set_task_needs_human(task_id, None)
        except Exception:
            logger.warning("needs_human_clear_failed task_id=%s", task_id)
    response = {
        "task": get_task(task_id),
        "status": "completed",
        "workflow": [item["agent_id"] for item in plan["agents"]],
        "plan": plan,
        "executions": executions,
    }
    if decision is not None:
        response["decision"] = decision
    return response


def _record_failure_decision(task_id, error):
    category = getattr(error, "category", "agent_execution")
    code = getattr(error, "code", "AGENT_UNEXPECTED_ERROR")
    execution_id = None
    cause = getattr(error, "original_failure", None) or error.__cause__
    while cause is not None:
        if execution_id is None:
            execution_id = getattr(cause, "execution_id", None)
        cause = cause.__cause__

    try:
        decision, reason = decide(category, code)
    except Exception:
        decision = STOP if category == "persistence" else NEEDS_HUMAN
        reason = "Decision could not be evaluated."

    try:
        logger.warning(
            "orchestration_failure task_id=%s execution_id=%s category=%s "
            "code=%s decision=%s reason=%s",
            task_id,
            execution_id if execution_id is not None else "none",
            category,
            code,
            decision,
            reason,
        )
    except Exception:
        # Decision logging is informational and must never change orchestration.
        pass


def _orchestrate_and_record(task_id):
    try:
        return _orchestrate_task(task_id)
    except Exception as error:
        if not isinstance(error, (TaskNotFoundError, TaskNotEligibleError)):
            _record_failure_decision(task_id, error)
        raise


# One orchestration at a time (the local model is the bottleneck), first come first served.
_queue = threading.Condition()
_waiting = []          # task ids waiting their turn, in arrival order
_running = [None]      # task id running now


def _join_queue(task_id):
    """Append a task to the queue. Caller holds _queue. Returns its position."""
    if task_id in _waiting or _running[0] == task_id:
        raise TaskNotEligibleError("queued")
    _waiting.append(task_id)
    position = len(_waiting)
    if _running[0] is not None or position > 1:
        # Only logged when the task really has to wait for another one.
        try:
            logger.warning("orchestration_queued task_id=%s position=%s", task_id, position)
        except Exception:
            pass
    return position


class LeftQueueError(TaskNotEligibleError):
    """The task was taken out of the queue (e.g. cancelled) before its turn.

    A synchronous caller gets the usual 409 task_not_eligible.
    """

    def __init__(self, task_id):
        super().__init__("left_queue")
        self.task_id = task_id


def _leave_queue(task_id):
    """Take a waiting task out of the queue. True if it was waiting."""
    with _queue:
        if task_id not in _waiting:
            return False
        _waiting.remove(task_id)
        _queue.notify_all()
    return True


def _run_in_turn(task_id):
    """Wait for this task's turn, orchestrate it, then hand the turn over."""
    with _queue:
        while task_id in _waiting and (_running[0] is not None or _waiting[0] != task_id):
            _queue.wait()
        if task_id not in _waiting:
            raise LeftQueueError(task_id)
        _waiting.pop(0)
        _running[0] = task_id
    try:
        _wait_for_ai(task_id)
        _forget_queued(task_id)
        return _orchestrate_and_record(task_id)
    finally:
        with _queue:
            _running[0] = None
            _queue.notify_all()


AI_RECHECK_SECONDS = 15
_ai_wake = threading.Event()
_ai_waits = {}   # task_id -> {"status", "since"} while holding the turn for the AI provider


def ai_waits():
    """{task_id: {"status", "since"}} for the task holding the turn until the AI is back."""
    with _queue:
        return {task_id: dict(item) for task_id, item in _ai_waits.items()}


def _wait_for_ai(task_id):
    """Hold the turn while the AI provider is down. Raises LeftQueueError if cancelled."""
    started = None
    _ai_wake.clear()  # a wake meant for an earlier wait must not cut this one short
    task = get_task(task_id)
    try:
        while True:
            health = check_ai_provider(force=True, model=effective_model(task),
                                       **_provider_kwargs(task))
            if health["status"] not in ("offline", "model_missing"):
                break
            if started is None:
                started = datetime.now(timezone.utc)
                logger.warning("orchestration_waiting_ai task_id=%s status=%s",
                               task_id, health["status"])
            with _queue:
                _ai_waits[task_id] = {"status": health["status"], "model": health.get("model"),
                                      "since": started.isoformat()}
            _ai_wake.wait(AI_RECHECK_SECONDS)
            _ai_wake.clear()
            task = get_task(task_id)
            if task is None or task["status"] != "pending":
                raise LeftQueueError(task_id)
    finally:
        with _queue:
            _ai_waits.pop(task_id, None)
    if started is not None:
        waited = (datetime.now(timezone.utc) - started).total_seconds()
        logger.warning("orchestration_ai_back task_id=%s waited_seconds=%s",
                       task_id, round(waited))


def _forget_queued(task_id):
    from app.memory.storage import set_task_queued

    try:
        set_task_queued(task_id, None)
    except Exception:
        logger.warning("queue_persist_failed task_id=%s", task_id)


def queue_positions():
    """{task_id: position} for tasks waiting their turn (1 = next)."""
    with _queue:
        return {task_id: index + 1 for index, task_id in enumerate(_waiting)}


def orchestrate_task(task_id):
    """Synchronous orchestration: waits its turn in the queue, then runs."""
    with _queue:
        _join_queue(task_id)
    return _run_in_turn(task_id)


def queue_orchestration(task_id):
    """Reserve a pending task for a background run. Returns the task.

    Raises TaskNotFoundError, or TaskNotEligibleError when the task is not
    pending or is already queued/running (two quick clicks start only one run).
    """
    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")
    with _queue:
        if task_id in _waiting or _running[0] == task_id:
            raise TaskNotEligibleError("queued")
        if task["status"] != "pending":
            raise TaskNotEligibleError(task["status"])
        position = _join_queue(task_id)
    from app.memory.storage import set_task_queued

    try:
        # Persisted so a restart can put the task back in line (S6-08).
        set_task_queued(task_id, datetime.now(timezone.utc).isoformat())
    except Exception:
        logger.warning("queue_persist_failed task_id=%s", task_id)
    return {**task, "queue_position": position}


def resume_queued_orchestrations():
    """Startup hook: put tasks queued before a restart back in line. Never raises.

    Returns the started threads (tests join them).
    """
    from app.memory.storage import take_queued_tasks

    try:
        task_ids = take_queued_tasks()
    except Exception:
        logger.warning("queue_resume_failed")
        return []
    threads = []
    for task_id in task_ids:
        with _queue:
            try:
                _join_queue(task_id)
            except TaskNotEligibleError:
                continue
        thread = threading.Thread(
            target=run_queued_orchestration, args=(task_id,), daemon=True,
            name=f"orchestration-{task_id}",
        )
        thread.start()
        threads.append(thread)
    if task_ids:
        logger.warning("orchestration_resumed task_ids=%s",
                       ",".join(str(task_id) for task_id in task_ids))
    return threads


def run_queued_orchestration(task_id):
    """Background body for a queued task. Logs the outcome; never raises."""
    result, decision, code = "failed", None, None
    try:
        response = _run_in_turn(task_id)
        result = response.get("status", "completed")
        decision = (response.get("decision") or {}).get("decision")
        code = (response.get("decision") or {}).get("code")
    except LeftQueueError:
        try:
            logger.warning("orchestration_skipped task_id=%s reason=left_queue", task_id)
        except Exception:
            pass
        return
    except Exception as error:
        code = getattr(error, "code", type(error).__name__)
        category = getattr(error, "category", None)
        if category:
            try:
                decision = decide(category, code)[0]
            except Exception:
                decision = None
    try:
        logger.warning(
            "orchestration_background task_id=%s result=%s decision=%s code=%s",
            task_id, result, decision, code,
        )
    except Exception:
        pass


def create_task_in_office(title, description, model=None, project=None):
    now = datetime.now(timezone.utc).isoformat()

    task_id = create_task(
        title=title,
        description=description,
        created_at=now,
        model=model,
        project=project,
    )

    return {
        "id": task_id,
        "title": title,
        "description": description,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "model": model,
        "project": project,
    }


_KEEP = object()  # "leave the model as it is"


def duplicate_task_in_office(task_id, model=_KEEP):
    """New pending task with the same text (S6-26). model=_KEEP inherits the original's."""
    original = get_task(task_id)
    if original is None:
        raise TaskNotFoundError("Task not found")
    if model is _KEEP:
        model = original.get("model")
    now = datetime.now(timezone.utc).isoformat()
    new_id = create_task(title=original["title"], description=original["description"],
                         created_at=now, model=model, duplicated_from=task_id,
                         project=original.get("project"))
    try:
        logger.warning("task_duplicated task_id=%s new_task_id=%s model=%s",
                       task_id, new_id, model or "default")
    except Exception:
        pass
    return get_task(new_id)


class TaskNotFlaggedError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__("Task is not flagged for human review or is in progress.")


def recover_interrupted_tasks():
    """Startup hook: fail tasks stuck in_progress by a restart. Never raises."""
    from app.memory.storage import recover_interrupted_orchestrations

    try:
        task_ids = recover_interrupted_orchestrations(datetime.now(timezone.utc).isoformat())
    except Exception:
        logger.warning("orchestration_recovery_failed")
        return []
    if task_ids:
        decision, reason = decide("orchestration", "ORCHESTRATION_INTERRUPTED")
        logger.warning(
            "orchestration_interrupted task_ids=%s decision=%s reason=%s",
            ",".join(str(task_id) for task_id in task_ids), decision, reason,
        )
    return task_ids


def review_task_in_office(task_id, action, note=None):
    """Approve or reopen a task flagged NEEDS_HUMAN. Returns the updated task."""
    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")
    note = (note or "").strip() or None
    now = datetime.now(timezone.utc).isoformat()
    if not review_task_needs_human(task_id, action, note, now):
        current = get_task(task_id)
        if current is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotFlaggedError(current["status"])
    try:
        logger.warning(
            "human_review task_id=%s action=%s previous_reason=%s",
            task_id, action, task.get("needs_human_reason"),
        )
    except Exception:
        pass
    return get_task(task_id)


class TaskNotCancellableError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Task cannot be cancelled from status '{status}'")


def cancel_task_in_office(task_id, note=None):
    """Cancel a pending or failed task. Returns the updated task."""
    from app.memory.storage import cancel_task

    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")
    note = (note or "").strip() or None
    if not cancel_task(task_id, note, datetime.now(timezone.utc).isoformat()):
        current = get_task(task_id)
        if current is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotCancellableError(current["status"])
    _leave_queue(task_id)
    _ai_wake.set()  # a task holding the turn for the AI re-checks its status now
    try:
        logger.warning("task_cancelled task_id=%s previous_status=%s",
                       task_id, task["status"])
    except Exception:
        pass
    return get_task(task_id)


class TaskNotEditableError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Task cannot be edited from status '{status}'")


def edit_task_in_office(task_id, title=None, description=None, model=_KEEP, project=_KEEP):
    """Edit title/description/model of a pending or failed task. Returns the task.

    model=None goes back to the default model; leave it out to keep the current one.
    """
    from app.memory.storage import edit_task

    fields = {k: v for k, v in (("title", title), ("description", description))
              if v is not None}
    if model is not _KEEP:
        fields["model"] = model
    if project is not _KEEP:
        fields["project"] = project
    if get_task(task_id) is None:
        raise TaskNotFoundError("Task not found")
    if not edit_task(task_id, fields, datetime.now(timezone.utc).isoformat()):
        current = get_task(task_id)
        if current is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotEditableError(current["status"])
    try:
        logger.warning("task_edited task_id=%s fields=%s", task_id, ",".join(fields))
    except Exception:
        pass
    return get_task(task_id)


class TaskNotRetryableError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Task cannot be retried from status '{status}'")


def retry_task_in_office(task_id):
    """Put a failed task back to pending and in the background queue.

    Returns the queued task (with queue_position); the caller starts
    run_queued_orchestration. Tasks flagged for human review go through
    Approve/Reopen instead.
    """
    from app.memory.storage import retry_task

    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")
    if not retry_task(task_id, datetime.now(timezone.utc).isoformat()):
        current = get_task(task_id)
        if current is None:
            raise TaskNotFoundError("Task not found")
        status = "needs_human" if current.get("needs_human_reason") else current["status"]
        raise TaskNotRetryableError(status)
    try:
        logger.warning("task_retry task_id=%s", task_id)
    except Exception:
        pass
    return queue_orchestration(task_id)


def update_task_in_office(task_id, status):
    now = datetime.now(timezone.utc).isoformat()

    from app.memory.storage import update_task_status_manually

    updated = update_task_status_manually(
        task_id=task_id,
        status=status,
        updated_at=now
    )

    if not updated:
        return None

    return get_task(task_id)


def get_office_plan():
    return {
        "office": "Astro AI Office",
        "workflow": [
            "analyze_request",
            "plan",
            "assign_agents",
            "implement",
            "test",
            "review",
            "complete"
        ],
        "agents": [
            "ui_ux_designer",
            "software_engineer",
            "qa_engineer"
        ]
    }
