import sqlite3
import json
from pathlib import Path


DB_PATH = Path("/app/data/office.db")


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    return connection


def initialize_database():
    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS agent_executions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                task_id INTEGER,
                agent_id TEXT NOT NULL,

                input TEXT NOT NULL,
                output TEXT,
                status TEXT NOT NULL DEFAULT 'running',
                error TEXT,

                started_at TEXT NOT NULL,
                finished_at TEXT,

                FOREIGN KEY (task_id)
                    REFERENCES tasks(id)
                    ON DELETE SET NULL
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS task_plans (
                plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL UNIQUE,
                objective TEXT NOT NULL,
                selected_agents TEXT NOT NULL,
                execution_order TEXT NOT NULL,
                reasoning_summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (status IN ('planned', 'executing', 'completed', 'failed')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)

        connection.commit()


# --------------------------------------------------
# TASKS
# --------------------------------------------------

def create_task(title, description, created_at):
    with get_connection() as connection:
        cursor = connection.execute("""
            INSERT INTO tasks (
                title,
                description,
                status,
                created_at,
                updated_at
            )
            VALUES (?, ?, 'pending', ?, ?)
        """, (title, description, created_at, created_at))

        connection.commit()

        return cursor.lastrowid


def get_tasks():
    with get_connection() as connection:
        cursor = connection.execute("""
            SELECT *
            FROM tasks
            ORDER BY id DESC
        """)

        return [dict(row) for row in cursor.fetchall()]


def get_task(task_id):
    with get_connection() as connection:
        cursor = connection.execute("""
            SELECT *
            FROM tasks
            WHERE id = ?
        """, (task_id,))

        row = cursor.fetchone()

        return dict(row) if row else None


def _decode_task_plan(row):
    if row is None:
        return None
    result = dict(row)
    result["selected_agents"] = json.loads(result["selected_agents"])
    result["execution_order"] = json.loads(result["execution_order"])
    return result


def save_task_plan(
    task_id,
    objective,
    selected_agents,
    execution_order,
    reasoning_summary,
    created_at,
):
    """Persist/update a pending Task's deterministic plan."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        task = connection.execute(
            "SELECT status FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task is None or task["status"] != "pending":
            connection.rollback()
            return None

        connection.execute("""
            INSERT INTO task_plans (
                task_id, objective, selected_agents, execution_order,
                reasoning_summary, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'planned', ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                objective = excluded.objective,
                selected_agents = excluded.selected_agents,
                execution_order = excluded.execution_order,
                reasoning_summary = excluded.reasoning_summary,
                status = 'planned',
                updated_at = excluded.updated_at
        """, (
            task_id,
            objective,
            json.dumps(selected_agents),
            json.dumps(execution_order),
            reasoning_summary,
            created_at,
            created_at,
        ))
        row = connection.execute(
            "SELECT * FROM task_plans WHERE task_id = ?", (task_id,)
        ).fetchone()
        connection.commit()
        return _decode_task_plan(row)


def get_task_plan(task_id):
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM task_plans WHERE task_id = ?", (task_id,)
        ).fetchone()
        return _decode_task_plan(row)


def claim_task_and_start_plan(task_id, updated_at):
    """Atomically claim a pending Task and move its plan to executing."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute("""
            UPDATE tasks SET status = 'in_progress', updated_at = ?
            WHERE id = ? AND status = 'pending'
        """, (updated_at, task_id))
        if cursor.rowcount != 1:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            connection.rollback()
            return False, dict(row) if row else None

        plan_cursor = connection.execute("""
            UPDATE task_plans SET status = 'executing', updated_at = ?
            WHERE task_id = ? AND status = 'planned'
        """, (updated_at, task_id))
        if plan_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Task plan could not transition to executing")

        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        connection.commit()
        return True, dict(row)


def transition_task_and_plan_status(task_id, status, updated_at):
    """Atomically transition an executing Task and its plan together."""
    if status not in {"completed", "failed"}:
        raise ValueError("Invalid Task and plan terminal status")

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        task_cursor = connection.execute("""
            UPDATE tasks SET status = ?, updated_at = ?
            WHERE id = ? AND status = 'in_progress'
        """, (status, updated_at, task_id))
        if task_cursor.rowcount != 1:
            connection.rollback()
            return False

        plan_cursor = connection.execute("""
            UPDATE task_plans SET status = ?, updated_at = ?
            WHERE task_id = ? AND status = 'executing'
        """, (status, updated_at, task_id))
        if plan_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Task plan status could not be synchronized")

        connection.commit()
        return True


def update_task_status(task_id, status, updated_at):
    allowed_statuses = {
        "pending",
        "in_progress",
        "completed",
        "failed",
    }

    if status not in allowed_statuses:
        raise ValueError("Invalid task status")

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = ?,
                updated_at = ?
            WHERE id = ?
        """, (status, updated_at, task_id))

        connection.commit()

        return cursor.rowcount > 0


def claim_task_for_orchestration(task_id, updated_at):
    """Atomically move a pending task to in_progress.

    Returns (claimed, current_task). The status read only classifies a failed
    conditional update; it is not used as the concurrency guard.
    """
    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = 'in_progress', updated_at = ?
            WHERE id = ? AND status = 'pending'
        """, (updated_at, task_id))
        connection.commit()
        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return cursor.rowcount == 1, dict(row) if row else None


def transition_task_status(task_id, expected_status, status, updated_at):
    allowed_transitions = {
        ("in_progress", "completed"),
        ("in_progress", "failed"),
    }
    if (expected_status, status) not in allowed_transitions:
        raise ValueError("Invalid orchestration task status transition")

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = ?, updated_at = ?
            WHERE id = ? AND status = ?
        """, (status, updated_at, task_id, expected_status))
        connection.commit()
        return cursor.rowcount == 1


def update_task_status_manually(task_id, status, updated_at):
    """Allow manual updates except changes involving the orchestration lock."""
    allowed_statuses = {"pending", "completed", "failed"}
    if status not in allowed_statuses:
        raise ValueError("Manual status must be pending, completed, or failed")

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = ?, updated_at = ?
            WHERE id = ? AND status != 'in_progress'
        """, (status, updated_at, task_id))
        connection.commit()
        return cursor.rowcount > 0


# --------------------------------------------------
# EXECUTION HISTORY
# --------------------------------------------------

def create_execution(
    task_id,
    agent_id,
    input_data,
    started_at,
):
    with get_connection() as connection:
        cursor = connection.execute("""
            INSERT INTO agent_executions (
                task_id,
                agent_id,
                input,
                status,
                started_at
            )
            VALUES (?, ?, ?, 'running', ?)
        """, (
            task_id,
            agent_id,
            input_data,
            started_at,
        ))

        connection.commit()

        return cursor.lastrowid


def finish_execution(
    execution_id,
    status,
    output,
    error,
    finished_at,
):
    allowed_statuses = {
        "completed",
        "failed",
    }

    if status not in allowed_statuses:
        raise ValueError("Invalid execution status")

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE agent_executions
            SET status = ?,
                output = ?,
                error = ?,
                finished_at = ?
            WHERE id = ?
              AND status = 'running'
        """, (
            status,
            output,
            error,
            finished_at,
            execution_id,
        ))

        connection.commit()

        return cursor.rowcount > 0


def get_execution(execution_id):
    with get_connection() as connection:
        cursor = connection.execute("""
            SELECT *
            FROM agent_executions
            WHERE id = ?
        """, (execution_id,))

        row = cursor.fetchone()

        return dict(row) if row else None


def get_executions(
    task_id=None,
    agent_id=None,
    status=None,
    limit=20,
    offset=0,
):
    query = """
        SELECT *
        FROM agent_executions
        WHERE 1=1
    """

    parameters = []

    if task_id is not None:
        query += " AND task_id = ?"
        parameters.append(task_id)

    if agent_id is not None:
        query += " AND agent_id = ?"
        parameters.append(agent_id)

    if status is not None:
        query += " AND status = ?"
        parameters.append(status)

    query += " ORDER BY id DESC"

    if limit is not None:
        query += " LIMIT ? OFFSET ?"
        parameters.extend([limit, offset])

    with get_connection() as connection:
        cursor = connection.execute(query, parameters)

        return [dict(row) for row in cursor.fetchall()]
