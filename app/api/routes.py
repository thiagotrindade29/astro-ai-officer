
from fastapi import APIRouter, HTTPException

from app.core.orchestrator import (
    create_task_in_office,
    get_office_plan,
    update_task_in_office,
)

from app.memory.storage import (
    initialize_database,
    get_tasks,
    get_task,
)

from app.models.schemas import (
    TaskRequest,
    AgentRunRequest,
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
# HEALTH
# --------------------------------------------------

@router.get("/health")
def health_check():
    return {
        "status": "online",
        "office": "Astro AI Office",
    }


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
    return create_task_in_office(
        title=request.title,
        description=request.description,
    )


@router.get("/tasks")
def list_tasks_endpoint():
    return get_tasks()


@router.get("/tasks/{task_id}")
def task_details(task_id: int):
    task = get_task(task_id)

    if task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found",
        )

    return task

@router.patch("/tasks/{task_id}/status")
def update_task_status_endpoint(
    task_id: int,
    request: TaskStatusUpdateRequest,
):
    task = update_task_in_office(
        task_id=task_id,
        status=request.status,
    )

    if task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found",
        )

    return task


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
):
    try:
        return run_agent(
            agent_id=agent_id,
            task=request.task,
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

    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"AI provider error: {str(error)}",
        )
