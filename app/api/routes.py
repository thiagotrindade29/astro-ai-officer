from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from typing import Literal

from app.core.orchestrator import (
    AgentExecutionFailure,
    TaskNotCancellableError,
    TaskNotEligibleError,
    TaskNotFlaggedError,
    TaskNotFoundError,
    TaskNotEditableError,
    TaskNotRetryableError,
    TaskStatusPersistenceError,
    cancel_task_in_office,
    edit_task_in_office,
    duplicate_task_in_office,
    retry_task_in_office,
    create_task_in_office,
    get_office_plan,
    ai_waits,
    orchestrate_task,
    pytest_phases,
    queue_orchestration,
    queue_positions,
    run_queued_orchestration,
    review_task_in_office,
    update_task_in_office,
)
from app.agents.errors import ExecutionFailure
from app.providers.health import check_ai_provider
from app.core import ai_budget
from app.core.task_report import build_task_report, final_code
from app.core.quality import compare_task_family, get_quality
from app.memory.backup import backup_database, backup_status, describe
from app.core.sandbox_tests import sandbox_health
from app.core.projects import effective_model, list_projects, project_path, provider_override
from app.core.dashboard import (
    get_dashboard_activity,
    get_dashboard_agents,
    get_dashboard_monitoring,
    get_dashboard_overview,
)

from app.memory.storage import (
    initialize_database,
    get_tasks,
    get_task,
    get_executions,
    get_execution,
    get_task_plan,
    get_running_progress,
)

from app.models.schemas import (
    TaskRequest,
    AgentRunRequest,
    TaskCancelRequest,
    TaskEditRequest,
    TaskDuplicateRequest,
    TaskReviewRequest,
    TaskStatusUpdateRequest,
)

from app.agents.registry import (
    list_agents,
    get_agent,
)


from app.agents.runner import run_agent


router = APIRouter()

# Initialize database
initialize_database()


# --------------------------------------------------
# DASHBOARD OBSERVABILITY
# --------------------------------------------------

@router.get("/dashboard/quality")
def dashboard_quality(days: int = Query(default=30, ge=1, le=365)):
    return get_quality(days=days)


@router.get("/dashboard/overview")
def dashboard_overview_endpoint():
    return get_dashboard_overview()


@router.get("/dashboard/agents")
def dashboard_agents_endpoint():
    return get_dashboard_agents()


@router.get("/dashboard/activity")
def dashboard_activity_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return get_dashboard_activity(limit=limit, offset=offset)


@router.get("/dashboard/monitoring")
def dashboard_monitoring_endpoint(
    limit: int = Query(default=8, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return get_dashboard_monitoring(limit=limit, offset=offset)


# --------------------------------------------------
# HEALTH
# --------------------------------------------------

@router.get("/health")
def health_check():
    return {
        "status": "online",
        "office": "Astro AI Office",
    }


@router.get("/health/sandbox")
def sandbox_health_check():
    return sandbox_health()


@router.get("/health/backup")
def backup_health_check():
    return backup_status()


@router.post("/backups", status_code=201)
def create_backup_endpoint():
    """Copy the database now (same rotation as the daily backup)."""
    if backup_status()["status"] == "disabled":
        raise HTTPException(status_code=409, detail={
            "code": "backups_disabled", "message": "ASTRO_DB_BACKUPS=0 turns backups off."})
    path = backup_database(reason="manual")
    if path is None:
        raise HTTPException(status_code=503, detail={
            "code": "backup_failed", "message": "The copy failed; see db_backup_failed in the log."})
    return describe(path)


@router.get("/health/ai")
def ai_health_check(model: str | None = Query(default=None, max_length=100)):
    return check_ai_provider(model=(model or "").strip() or None)


def _validate_task_project(project):
    """422 when a task points to a project folder that does not exist (S7-01)."""
    if project is not None and project_path(project) is None:
        raise HTTPException(status_code=422, detail={
            "code": "project_not_found",
            "message": f"Project '{project}' is not a folder in ASTRO_PROJECTS_DIR.",
            "projects": [item["name"] for item in list_projects()],
        })


def _validate_task_model(model):
    """422 when a task asks for a model this office cannot run (S6-25)."""
    if model is None:
        return
    health = check_ai_provider(model=model)
    if health["provider"] != "ollama":
        raise HTTPException(status_code=422, detail={
            "code": "task_model_unsupported",
            "message": f"A task model needs AI_PROVIDER=ollama (now {health['provider']}).",
        })
    if health["status"] == "model_missing":
        raise HTTPException(status_code=422, detail={
            "code": "model_not_installed",
            "message": health["message"],
            "models": health.get("models", []),
        })


def _require_ai_ready(task_id=None):
    """503 before touching the task when the AI provider cannot answer its model."""
    task = get_task(task_id) if task_id is not None else None
    override = provider_override(task)
    _require_model_ready(effective_model(task), **({"provider": override} if override else {}))


def _require_model_ready(model, **provider):
    """503 when the AI provider cannot answer this model (None: the default one).

    provider: {"provider": name} for a project task on ASTRO_PROJECT_PROVIDER (S7-05).
    """
    health = check_ai_provider(model=model, **provider)
    if health["status"] in ("offline", "model_missing"):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "ai_provider_unavailable",
                "status": health["status"],
                "message": health["message"],
            },
        )


# --------------------------------------------------
# OFFICE
# --------------------------------------------------

@router.get("/office")
def get_office():
    return {
        "office": "Astro AI Office",
        "status": "online",
        "version": "0.1.0",
        "message": "O escritório de IA está funcionando.",
    }


# --------------------------------------------------
# OFFICE PLAN
# --------------------------------------------------

@router.get("/plan")
def office_plan():
    return get_office_plan()


# --------------------------------------------------
# TASKS
# --------------------------------------------------

@router.post("/tasks")
def create_task(request: TaskRequest):
    _validate_task_project(request.project)
    _validate_task_model(request.model)
    return create_task_in_office(
        title=request.title,
        description=request.description,
        model=request.model,
        project=request.project,
    )


@router.get("/ai/usage")
def ai_usage_endpoint():
    """This month's spend on paid AI calls and ASTRO_AI_BUDGET_USD (S7-07)."""
    return ai_budget.summary()


@router.get("/projects")
def list_projects_endpoint():
    """Existing projects a task can work on (folders in ASTRO_PROJECTS_DIR)."""
    return list_projects()


def _with_queue_position(task, positions, progress=None, pytest=None, waits=None):
    if task["id"] in positions and task.get("status") == "pending":
        task = {**task, "queue_position": positions[task["id"]]}
    if task["id"] in (waits or {}) and task.get("status") == "pending":
        task = {**task, "waiting_for_ai": waits[task["id"]]}
    if task.get("status") != "in_progress":
        return task
    running = (progress or {}).get(task["id"])
    if not running and task["id"] in (pytest or {}):
        return {**task, "progress": {
            "phase": "pytest", "agent_id": None,
            "started_at": pytest[task["id"]], "step": None, "total_steps": None,
        }}
    if running:
        order = running.get("execution_order") or None
        step = None
        if order and running["agent_id"] in order:
            step = order.index(running["agent_id"]) + 1
        task = {**task, "progress": {
            "phase": "agent",
            "agent_id": running["agent_id"],
            "started_at": running["started_at"],
            "step": step,
            "total_steps": len(order) if order else None,
        }}
    return task


@router.get("/tasks")
def list_tasks_endpoint():
    positions = queue_positions()
    progress, pytest, waits = get_running_progress(), pytest_phases(), ai_waits()
    return [_with_queue_position(task, positions, progress, pytest, waits)
            for task in get_tasks()]


@router.get("/tasks/{task_id}")
def task_details(task_id: int):
    task = get_task(task_id)

    if task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found",
        )

    return _with_queue_position(task, queue_positions(), get_running_progress(),
                                pytest_phases(), ai_waits())


@router.patch("/tasks/{task_id}")
def edit_task_endpoint(task_id: int, request: TaskEditRequest):
    """Fix the title/description of a pending or failed task."""
    extra = {}
    if request.changes_model:
        _validate_task_model(request.model)
        extra["model"] = request.model
    if request.changes_project:
        _validate_task_project(request.project)
        extra["project"] = request.project
    try:
        task = edit_task_in_office(task_id, request.title, request.description, **extra)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except TaskNotEditableError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_editable",
                "message": str(error),
                "status": error.status,
            },
        )
    return _with_queue_position(task, queue_positions())


@router.post("/tasks/{task_id}/duplicate")
def duplicate_task_endpoint(
    task_id: int,
    background_tasks: BackgroundTasks,
    request: TaskDuplicateRequest | None = None,
    orchestrate: bool = False,
):
    """New pending copy of a task (any status), e.g. to run it with another model.

    orchestrate=true also queues the copy (202), after checking the AI can run its model.
    """
    extra = {}
    if request is not None and request.changes_model:
        _validate_task_model(request.model)
        extra["model"] = request.model
    if orchestrate:
        original = get_task(task_id)
        if original is None:
            raise HTTPException(status_code=404, detail="Task not found")
        copy = {**original, **extra}
        override = provider_override(copy)
        _require_model_ready(effective_model(copy),
                             **({"provider": override} if override else {}))
    try:
        copy = duplicate_task_in_office(task_id, **extra)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    if not orchestrate:
        return copy
    try:
        queued = queue_orchestration(copy["id"])
    except (TaskNotFoundError, TaskNotEligibleError) as error:
        raise HTTPException(status_code=409, detail={
            "code": "task_not_eligible", "message": str(error), "task": copy})
    background_tasks.add_task(run_queued_orchestration, copy["id"])
    return JSONResponse(status_code=202, content={**queued, "orchestration": "queued"})


@router.get("/tasks/{task_id}/compare")
def compare_task_endpoint(task_id: int):
    """The task, its original and its copies side by side, each with its latest run."""
    family = compare_task_family(task_id)
    if family is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return family


@router.get("/tasks/{task_id}/code")
def task_code_endpoint(task_id: int):
    """The final code of the task (latest engineer run of the active plan)."""
    code = final_code(task_id)
    if code is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return code


@router.get("/tasks/{task_id}/report")
def task_report_endpoint(task_id: int):
    """Markdown report (plan, final code, pytest, QA, executions) as a download."""
    report = build_task_report(task_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return Response(
        content=report,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="task_{task_id}.md"'},
    )


@router.get("/tasks/{task_id}/plan")
def task_plan_endpoint(task_id: int):
    task = get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")

    plan = get_task_plan(task_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Task plan not found")
    return plan

@router.patch("/tasks/{task_id}/status")
def update_task_status_endpoint(
    task_id: int,
    request: TaskStatusUpdateRequest,
):
    existing_task = get_task(task_id)
    if existing_task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if existing_task["status"] == "in_progress" or request.status == "in_progress":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_status_locked",
                "message": "Manual status changes are not allowed for an actively orchestrated Task.",
                "status": existing_task["status"],
            },
        )
    task = update_task_in_office(
        task_id=task_id,
        status=request.status,
    )

    if task is None:
        if get_task(task_id) is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "task_status_locked",
                    "message": "Task status changed concurrently; retry with the current status.",
                },
            )
        raise HTTPException(
            status_code=404,
            detail="Task not found",
        )

    return task


@router.post("/tasks/{task_id}/review")
def review_task_endpoint(task_id: int, request: TaskReviewRequest):
    """Human decision for a task flagged NEEDS_HUMAN: approve or reopen."""
    try:
        return review_task_in_office(task_id, request.action, request.note)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except TaskNotFlaggedError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_flagged",
                "message": str(error),
                "status": error.status,
            },
        )


@router.post("/tasks/{task_id}/cancel")
def cancel_task_endpoint(task_id: int, request: TaskCancelRequest | None = None):
    """Cancel a pending or failed task; its history is kept."""
    try:
        return cancel_task_in_office(task_id, request.note if request else None)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except TaskNotCancellableError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_cancellable",
                "message": str(error),
                "status": error.status,
            },
        )


@router.post("/tasks/{task_id}/retry")
def retry_task_endpoint(task_id: int, background_tasks: BackgroundTasks):
    """Run a failed task again in the background; its history is kept."""
    _require_ai_ready(task_id)
    try:
        task = retry_task_in_office(task_id)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except TaskNotRetryableError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_retryable",
                "message": str(error),
                "status": error.status,
            },
        )
    except TaskNotEligibleError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_eligible",
                "message": str(error),
                "status": error.status,
            },
        )
    background_tasks.add_task(run_queued_orchestration, task_id)
    return JSONResponse(status_code=202, content={**task, "orchestration": "queued"})


@router.post("/tasks/{task_id}/orchestrate")
def orchestrate_task_endpoint(
    task_id: int, background_tasks: BackgroundTasks, background: bool = False
):
    _require_ai_ready(task_id)
    try:
        if background:
            # Answer now; the run happens after the response (202 Accepted).
            task = queue_orchestration(task_id)
            background_tasks.add_task(run_queued_orchestration, task_id)
            return JSONResponse(
                status_code=202, content={**task, "orchestration": "queued"},
            )
        return orchestrate_task(task_id)
    except TaskNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except TaskNotEligibleError as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "task_not_eligible",
                "message": str(error),
                "status": error.status,
            },
        )
    except AgentExecutionFailure as error:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "agent_execution_failed",
                "failure_category": error.category,
                "failure_code": error.code,
                "message": error.message,
                "failed_agent": error.agent_id,
                "completed_executions": error.completed_executions,
                "plan": error.plan,
            },
        )
    except TaskStatusPersistenceError as error:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "task_status_persistence_failed",
                "failure_category": error.category,
                "failure_code": error.code,
                "message": str(error),
            },
        )


# --------------------------------------------------
# AGENTS
# --------------------------------------------------

@router.get("/agents")
def agents_list():
    return list_agents()


@router.get("/agents/{agent_id}")
def agent_details(agent_id: str):
    agent = get_agent(agent_id)

    if agent is None:
        raise HTTPException(
            status_code=404,
            detail="Agent not found",
        )

    return agent


# --------------------------------------------------
# AGENT EXECUTION
# --------------------------------------------------

@router.post("/agents/{agent_id}/run")
def execute_agent(
    agent_id: str,
    request: AgentRunRequest,
    task_id: int | None = None,
):
    if task_id is not None:
        linked_task = get_task(task_id)

        if linked_task is None:
            raise HTTPException(
                status_code=404,
                detail="Task not found",
            )

    try:
        return run_agent(
            agent_id=agent_id,
            task=request.task,
            task_id=task_id,
        )

    except ValueError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        )

    except FileNotFoundError as error:
        raise HTTPException(
            status_code=500,
            detail=str(error),
        )

    except ExecutionFailure as error:
        legacy_status = 404 if error.code in {
            "AGENT_NOT_REGISTERED",
            "INSTRUCTION_NOT_CONFIGURED",
            "PROVIDER_UNSUPPORTED",
        } else 502
        raise HTTPException(
            status_code=legacy_status,
            detail=error.safe_message,
        )

    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"AI provider error: {str(error)}",
        )

# --------------------------------------------------
# EXECUTION HISTORY
# --------------------------------------------------

@router.get("/executions")
def list_executions_endpoint(
    agent_id: str | None = None,
    status: Literal["running", "completed", "failed"] | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return get_executions(
        agent_id=agent_id,
        status=status,
        limit=limit,
        offset=offset,
    )

@router.get("/executions/{execution_id}")
def execution_details_endpoint(execution_id: int):
    execution = get_execution(execution_id)

    if execution is None:
        raise HTTPException(
            status_code=404,
            detail="Execution not found",
        )

    return execution

@router.get("/tasks/{task_id}/executions")
def task_executions_endpoint(
    task_id: int,
    agent_id: str | None = None,
    status: Literal["running", "completed", "failed"] | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    task = get_task(task_id)

    if task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found",
        )

    executions = get_executions(
        task_id=task_id,
        agent_id=agent_id,
        status=status,
        limit=limit,
        offset=offset,
    )

    return executions
