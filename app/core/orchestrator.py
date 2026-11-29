
from datetime import datetime, timezone

from app.memory.storage import (
    create_task,
    get_task,
    update_task_status,
)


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

    updated = update_task_status(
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
