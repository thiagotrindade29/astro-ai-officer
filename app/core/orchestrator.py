
from datetime import datetime, timezone

from app.memory.storage import (
    claim_task_for_orchestration,
    create_task,
    get_task,
    transition_task_status,
)
from app.agents.runner import run_agent
from app.core.planner import create_execution_plan


class TaskNotFoundError(Exception):
    pass


class TaskNotEligibleError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Task cannot be orchestrated from status '{status}'")


class TaskStatusPersistenceError(Exception):
    pass


class AgentExecutionFailure(Exception):
    def __init__(self, agent_id, message, completed_executions, plan):
        self.agent_id = agent_id
        self.message = message
        self.completed_executions = completed_executions
        self.plan = plan
        super().__init__(message)


ROLE_CONTEXTS = {
    "ui_ux_designer": "Analise requisitos, usuários, fluxos e critérios de UX/UI. Entregue recomendações de interface e acessibilidade.",
    "software_engineer": "Com base na tarefa e no contexto anterior, proponha arquitetura e implementação técnica concreta.",
    "qa_engineer": "Com base na tarefa e nas análises anteriores, defina validações, casos de teste e riscos de qualidade.",
}


def _orchestration_input(task, agent_id, responsibility, prior_executions):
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
    return "\n\n".join(sections)


def orchestrate_task(task_id):
    task = get_task(task_id)
    if task is None:
        raise TaskNotFoundError("Task not found")

    plan = create_execution_plan(task)

    claimed, current_task = claim_task_for_orchestration(
        task_id=task_id,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )
    if not claimed:
        if current_task is None:
            raise TaskNotFoundError("Task not found")
        raise TaskNotEligibleError(current_task["status"])

    executions = []
    for planned_agent in plan["agents"]:
        agent_id = planned_agent["agent_id"]
        try:
            result = run_agent(
                agent_id=agent_id,
                task=_orchestration_input(
                    current_task,
                    agent_id,
                    planned_agent["responsibility"],
                    executions,
                ),
                task_id=task_id,
            )
            executions.append({
                "agent_id": result["agent_id"],
                "agent_name": result["agent_name"],
                "provider": result["provider"],
                "model": result["model"],
                "status": result["status"],
                "response": result["response"],
            })
        except Exception as error:
            failure = AgentExecutionFailure(agent_id, str(error), executions, plan)
            try:
                updated = transition_task_status(
                    task_id, "in_progress", "failed",
                    datetime.now(timezone.utc).isoformat(),
                )
            except Exception as persistence_error:
                raise TaskStatusPersistenceError(
                    f"Agent '{agent_id}' failed and Task failure status could not be persisted: {persistence_error}"
                ) from persistence_error
            if not updated:
                raise TaskStatusPersistenceError(
                    f"Agent '{agent_id}' failed, but Task status was not in_progress and could not be set to failed"
                ) from failure
            raise failure from error

    try:
        updated = transition_task_status(
            task_id, "in_progress", "completed",
            datetime.now(timezone.utc).isoformat(),
        )
    except Exception as error:
        raise TaskStatusPersistenceError(
            f"All agents completed, but Task completion status could not be persisted: {error}"
        ) from error
    if not updated:
        raise TaskStatusPersistenceError(
            "All agents completed, but Task status was not in_progress and could not be set to completed"
        )

    return {
        "task": get_task(task_id),
        "status": "completed",
        "workflow": [item["agent_id"] for item in plan["agents"]],
        "plan": plan,
        "executions": executions,
    }


def create_task_in_office(title, description):
    now = datetime.now(timezone.utc).isoformat()

    task_id = create_task(
        title=title,
        description=description,
        created_at=now
    )

    return {
        "id": task_id,
        "title": title,
        "description": description,
        "status": "pending",
        "created_at": now,
        "updated_at": now
    }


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
