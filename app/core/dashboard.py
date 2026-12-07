"""Read-only aggregations for the Astro AI Office observability API."""

from datetime import datetime, timezone

from app.agents.registry import list_agents
from app.memory.storage import get_executions, get_task, get_tasks


RECENT_EXECUTIONS_LIMIT = 10


def _timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (AttributeError, TypeError, ValueError):
        return None


def _execution_summary(execution):
    started = execution.get("started_at")
    finished = execution.get("finished_at")
    start_time = _timestamp(started)
    finish_time = _timestamp(finished)
    end_time = finish_time
    if end_time is None and execution.get("status") == "running" and start_time:
        end_time = datetime.now(timezone.utc)

    duration = None
    if start_time and end_time:
        duration = max(0.0, round((end_time - start_time).total_seconds(), 3))

    return {
        "id": execution.get("id"),
        "task_id": execution.get("task_id"),
        "agent_id": execution.get("agent_id"),
        "status": execution.get("status"),
        "started_at": started,
        "finished_at": finished,
        "duration_seconds": duration,
        "sandbox_tests": (
            {"status": execution.get("sandbox_status"),
             "summary": execution.get("sandbox_summary") or ""}
            if execution.get("sandbox_status") else None
        ),
    }


def get_dashboard_overview():
    tasks = get_tasks()
    counts = {status: 0 for status in (
        "pending", "in_progress", "completed", "failed", "cancelled"
    )}
    for task in tasks:
        if task.get("status") in counts:
            counts[task["status"]] += 1
    needs_human = [task["id"] for task in tasks if task.get("needs_human_reason")]

    running = get_executions(status="running", limit=None)
    executing_agents = sorted({row.get("agent_id") for row in running if row.get("agent_id")})
    recent = get_executions(limit=RECENT_EXECUTIONS_LIMIT)

    return {
        "tasks": {
            "total": len(tasks), **counts,
            "needs_human": len(needs_human),
            "needs_human_task_ids": needs_human,
        },
        "agents": {
            "total": len(list_agents()),
            "currently_executing": len(executing_agents),
            "executing_agent_ids": executing_agents,
        },
        "recent_executions": [_execution_summary(item) for item in recent],
    }


def get_dashboard_agents():
    running = get_executions(status="running", limit=None)
    active_by_agent = {}
    for execution in running:
        agent_id = execution.get("agent_id")
        if agent_id:
            active_by_agent.setdefault(agent_id, []).append(execution)

    result = []
    for agent in list_agents():
        agent_id = agent["id"]
        active_executions = active_by_agent.get(agent_id, [])
        recent = get_executions(agent_id=agent_id, limit=1)
        last_execution = _execution_summary(recent[0]) if recent else None

        tasks_by_id = {}
        for execution in active_executions:
            task_id = execution.get("task_id")
            if task_id is not None and task_id not in tasks_by_id:
                task = get_task(task_id)
                if task:
                    tasks_by_id[task_id] = {
                        "id": task_id,
                        "title": task.get("title"),
                    }
        current_tasks = list(tasks_by_id.values())

        result.append({
            "agent_id": agent_id,
            "name": agent.get("name"),
            "persisted_status": agent.get("status"),
            "current_status": "executing" if active_executions else "idle",
            "current_status_source": "derived_from_running_execution_history",
            "current_task": current_tasks[0] if len(current_tasks) == 1 else None,
            "current_tasks": current_tasks,
            "last_execution": last_execution,
            "last_execution_status": last_execution["status"] if last_execution else None,
        })
    return result


def get_dashboard_activity(limit=20, offset=0):
    rows = get_executions(limit=limit + 1, offset=offset)
    has_more = len(rows) > limit
    items = rows[:limit]
    return {
        "items": [_execution_summary(item) for item in items],
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
    }


def get_dashboard_monitoring(limit=20, offset=0):
    """One polling snapshot for the dashboard, composed from the existing safe observability views."""
    return {
        "overview": get_dashboard_overview(),
        "agents": get_dashboard_agents(),
        "activity": get_dashboard_activity(limit=limit, offset=offset),
    }
