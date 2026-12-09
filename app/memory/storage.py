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

        connection.execute("""
            CREATE TABLE IF NOT EXISTS task_plan_revisions (
                plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                revision_number INTEGER NOT NULL,
                objective TEXT NOT NULL,
                selected_agents TEXT NOT NULL,
                execution_order TEXT NOT NULL,
                reasoning_summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'planned'
                    CHECK (status IN ('planned', 'executing', 'completed', 'failed')),
                failure_category TEXT,
                failure_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (task_id, revision_number),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)

        # Keep task_plans as the current-plan projection for compatibility;
        # revisions are the append-only source of plan identity and history.
        plan_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(task_plans)")
        }
        if "active_plan_id" not in plan_columns:
            connection.execute("""
                ALTER TABLE task_plans ADD COLUMN active_plan_id INTEGER
                    REFERENCES task_plan_revisions(plan_id)
            """)

        task_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(tasks)")
        }
        for column in ("needs_human_reason", "human_review", "human_review_note",
                       "human_reviewed_at", "queued_at", "model", "project"):
            if column not in task_columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
        if "duplicated_from" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN duplicated_from INTEGER")

        execution_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(agent_executions)")
        }
        if "plan_id" not in execution_columns:
            connection.execute("""
                ALTER TABLE agent_executions ADD COLUMN plan_id INTEGER
                    REFERENCES task_plan_revisions(plan_id) ON DELETE SET NULL
            """)
        if "failure_category" not in execution_columns:
            connection.execute(
                "ALTER TABLE agent_executions ADD COLUMN failure_category TEXT"
            )
        if "failure_code" not in execution_columns:
            connection.execute(
                "ALTER TABLE agent_executions ADD COLUMN failure_code TEXT"
            )
        for column in ("sandbox_status", "sandbox_summary", "sandbox_output",
                       "provider", "model"):
            if column not in execution_columns:
                connection.execute(
                    f"ALTER TABLE agent_executions ADD COLUMN {column} TEXT"
                )

        revision_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(task_plan_revisions)")
        }
        if "failure_category" not in revision_columns:
            connection.execute(
                "ALTER TABLE task_plan_revisions ADD COLUMN failure_category TEXT"
            )
        if "failure_code" not in revision_columns:
            connection.execute(
                "ALTER TABLE task_plan_revisions ADD COLUMN failure_code TEXT"
            )

        # Upgrade existing databases without inventing execution-to-plan links.
        connection.execute("""
            INSERT OR IGNORE INTO task_plan_revisions (
                plan_id, task_id, revision_number, objective, selected_agents,
                execution_order, reasoning_summary, status, created_at, updated_at
            )
            SELECT plan_id, task_id, 1, objective, selected_agents,
                   execution_order, reasoning_summary, status, created_at, updated_at
            FROM task_plans
        """)
        connection.execute("""
            UPDATE task_plans
            SET active_plan_id = plan_id
            WHERE active_plan_id IS NULL
        """)

        connection.commit()


# --------------------------------------------------
# TASKS
# --------------------------------------------------

def create_task(title, description, created_at, model=None, duplicated_from=None,
                project=None):
    with get_connection() as connection:
        cursor = connection.execute("""
            INSERT INTO tasks (
                title,
                description,
                status,
                created_at,
                updated_at,
                model,
                duplicated_from,
                project
            )
            VALUES (?, ?, 'pending', ?, ?, ?, ?, ?)
        """, (title, description, created_at, created_at, model, duplicated_from, project))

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


def _get_active_task_plan(connection, task_id):
    row = connection.execute("""
        SELECT revision.*
        FROM task_plans AS active
        JOIN task_plan_revisions AS revision
          ON revision.plan_id = active.active_plan_id
        WHERE active.task_id = ?
    """, (task_id,)).fetchone()
    plan = _decode_task_plan(row)
    if plan is not None:
        plan.pop("revision_number", None)
    return plan


def save_task_plan(
    task_id,
    objective,
    selected_agents,
    execution_order,
    reasoning_summary,
    created_at,
    create_revision=True,
):
    """Append a plan revision and update the compatibility current-plan row."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        task = connection.execute(
            "SELECT status FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task is None or task["status"] != "pending":
            connection.rollback()
            return None

        active = connection.execute("""
            SELECT active.status, active.active_plan_id
            FROM task_plans AS active
            WHERE active.task_id = ?
        """, (task_id,)).fetchone()
        if (
            not create_revision
            and active is not None
            and active["status"] == "planned"
            and active["active_plan_id"] is not None
        ):
            plan = _get_active_task_plan(connection, task_id)
            connection.commit()
            return plan

        revision_number = connection.execute("""
            SELECT COALESCE(MAX(revision_number), 0) + 1
            FROM task_plan_revisions WHERE task_id = ?
        """, (task_id,)).fetchone()[0]
        revision_cursor = connection.execute("""
            INSERT INTO task_plan_revisions (
                task_id, revision_number, objective, selected_agents,
                execution_order, reasoning_summary, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)
        """, (
            task_id,
            revision_number,
            objective,
            json.dumps(selected_agents),
            json.dumps(execution_order),
            reasoning_summary,
            created_at,
            created_at,
        ))
        revision_id = revision_cursor.lastrowid

        connection.execute("""
            INSERT INTO task_plans (
                task_id, objective, selected_agents, execution_order,
                reasoning_summary, status, created_at, updated_at, active_plan_id
            ) VALUES (?, ?, ?, ?, ?, 'planned', ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                objective = excluded.objective,
                selected_agents = excluded.selected_agents,
                execution_order = excluded.execution_order,
                reasoning_summary = excluded.reasoning_summary,
                status = 'planned',
                updated_at = excluded.updated_at,
                active_plan_id = excluded.active_plan_id
        """, (
            task_id,
            objective,
            json.dumps(selected_agents),
            json.dumps(execution_order),
            reasoning_summary,
            created_at,
            created_at,
            revision_id,
        ))
        plan = _get_active_task_plan(connection, task_id)
        connection.commit()
        return plan


def get_running_progress():
    """Latest running execution of each in_progress task, with its plan order.

    Returns {task_id: {"agent_id", "started_at", "execution_order"}}; execution_order
    is None without an active plan. Running rows left in other tasks are ignored.
    """
    with get_connection() as connection:
        rows = connection.execute("""
            SELECT execution.task_id, execution.agent_id, execution.started_at
            FROM agent_executions AS execution
            JOIN tasks ON tasks.id = execution.task_id
            WHERE execution.status = 'running' AND tasks.status = 'in_progress'
            ORDER BY execution.id
        """).fetchall()
        progress = {}
        for row in rows:
            progress[row["task_id"]] = {
                "agent_id": row["agent_id"], "started_at": row["started_at"],
            }
        for task_id, item in progress.items():
            plan = _get_active_task_plan(connection, task_id)
            item["execution_order"] = (plan or {}).get("execution_order")
        return progress


def get_task_plan(task_id):
    with get_connection() as connection:
        return _get_active_task_plan(connection, task_id)


def get_task_plan_revisions(task_id):
    with get_connection() as connection:
        rows = connection.execute("""
            SELECT * FROM task_plan_revisions
            WHERE task_id = ?
            ORDER BY revision_number ASC
        """, (task_id,)).fetchall()
        return [_decode_task_plan(row) for row in rows]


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

        revision_cursor = connection.execute("""
            UPDATE task_plan_revisions
            SET status = 'executing', updated_at = ?
            WHERE plan_id = (
                SELECT active_plan_id FROM task_plans WHERE task_id = ?
            ) AND status = 'planned'
        """, (updated_at, task_id))
        if revision_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Active Task plan revision could not transition to executing")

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

        revision_cursor = connection.execute("""
            UPDATE task_plan_revisions
            SET status = ?, updated_at = ?
            WHERE plan_id = (
                SELECT active_plan_id FROM task_plans WHERE task_id = ?
            ) AND status = 'executing'
        """, (status, updated_at, task_id))
        if revision_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Active Task plan revision status could not be synchronized")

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
    plan_id=None,
    provider=None,
    model=None,
):
    with get_connection() as connection:
        if plan_id is not None:
            plan = connection.execute(
                "SELECT task_id FROM task_plan_revisions WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if plan is None or task_id is None or plan["task_id"] != task_id:
                raise ValueError("Execution plan_id must belong to its Task")

        cursor = connection.execute("""
            INSERT INTO agent_executions (
                task_id,
                agent_id,
                input,
                status,
                started_at,
                plan_id,
                provider,
                model
            )
            VALUES (?, ?, ?, 'running', ?, ?, ?, ?)
        """, (
            task_id,
            agent_id,
            input_data,
            started_at,
            plan_id,
            provider,
            model,
        ))

        connection.commit()

        return cursor.lastrowid


def finish_execution(
    execution_id,
    status,
    output,
    error,
    finished_at,
    failure_category=None,
    failure_code=None,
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
                finished_at = ?,
                failure_category = ?,
                failure_code = ?
            WHERE id = ?
              AND status = 'running'
        """, (
            status,
            output,
            error,
            finished_at,
            failure_category,
            failure_code,
            execution_id,
        ))

        connection.commit()

        return cursor.rowcount > 0


SANDBOX_OUTPUT_LIMIT = 800


def save_execution_sandbox_result(execution_id, status, summary, output):
    """Store the pytest sandbox result of one execution's code. Returns True if saved."""
    if isinstance(execution_id, bool) or not isinstance(execution_id, int):
        return False
    output = str(output or "")[-SANDBOX_OUTPUT_LIMIT:]
    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE agent_executions
            SET sandbox_status = ?, sandbox_summary = ?, sandbox_output = ?
            WHERE id = ?
        """, (str(status or ""), str(summary or ""), output, execution_id))
        connection.commit()
        return cursor.rowcount > 0


INTERRUPTED_CATEGORY = "orchestration"
INTERRUPTED_CODE = "ORCHESTRATION_INTERRUPTED"


def recover_interrupted_orchestrations(updated_at):
    """Fail work left running by a previous process (restart mid-orchestration).

    Call only at startup, before any orchestration can run in this process.
    Returns the ids of the tasks moved from in_progress to failed.
    """
    message = "Orchestration was interrupted (app restarted)."
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        task_ids = [row[0] for row in connection.execute(
            "SELECT id FROM tasks WHERE status = 'in_progress' ORDER BY id"
        )]
        connection.execute("""
            UPDATE agent_executions
            SET status = 'failed', error = ?, finished_at = ?,
                failure_category = ?, failure_code = ?
            WHERE status = 'running'
        """, (message, updated_at, INTERRUPTED_CATEGORY, INTERRUPTED_CODE))
        connection.execute("""
            UPDATE task_plan_revisions
            SET status = 'failed', updated_at = ?, failure_category = ?, failure_code = ?
            WHERE status = 'executing'
        """, (updated_at, INTERRUPTED_CATEGORY, INTERRUPTED_CODE))
        connection.execute("""
            UPDATE task_plans SET status = 'failed', updated_at = ?
            WHERE status = 'executing'
        """, (updated_at,))
        connection.execute("""
            UPDATE tasks SET status = 'failed', updated_at = ?
            WHERE status = 'in_progress'
        """, (updated_at,))
        connection.commit()
        return task_ids


def set_task_needs_human(task_id, reason):
    """Flag a task for human review, or clear the flag with reason=None."""
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE tasks SET needs_human_reason = ? WHERE id = ?",
            (None if reason is None else str(reason), task_id),
        )
        connection.commit()
        return cursor.rowcount > 0


REVIEW_ACTIONS = {"approve": "approved", "reopen": "reopened"}


def review_task_needs_human(task_id, action, note, reviewed_at):
    """Resolve a needs-human flag in one transaction.

    approve keeps the status; reopen moves the task back to pending.
    Returns True when the task was flagged and not in progress.
    """
    if action not in REVIEW_ACTIONS:
        raise ValueError("Review action must be approve or reopen")
    status_sql = "status = 'pending', updated_at = ?," if action == "reopen" else ""
    parameters = [reviewed_at] if action == "reopen" else []
    parameters += [REVIEW_ACTIONS[action], note, reviewed_at, task_id]
    with get_connection() as connection:
        cursor = connection.execute(f"""
            UPDATE tasks
            SET {status_sql}
                needs_human_reason = NULL,
                human_review = ?,
                human_review_note = ?,
                human_reviewed_at = ?
            WHERE id = ?
              AND needs_human_reason IS NOT NULL
              AND status != 'in_progress'
        """, parameters)
        connection.commit()
        return cursor.rowcount > 0


def set_task_queued(task_id, queued_at):
    """Persist (or clear, with None) a task's place in the background queue."""
    with get_connection() as connection:
        connection.execute(
            "UPDATE tasks SET queued_at = ? WHERE id = ?", (queued_at, task_id)
        )
        connection.commit()


def take_queued_tasks():
    """Ids of pending tasks left in the queue, oldest first; clears stale marks."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute("""
            SELECT id FROM tasks
            WHERE queued_at IS NOT NULL AND status = 'pending'
            ORDER BY queued_at, id
        """).fetchall()
        connection.execute("""
            UPDATE tasks SET queued_at = NULL
            WHERE queued_at IS NOT NULL AND status != 'pending'
        """)
        connection.commit()
        return [row[0] for row in rows]


CANCELLABLE_STATUSES = ("pending", "failed")


def cancel_task(task_id, note, cancelled_at):
    """Move a pending/failed task to cancelled, keeping its history. True if done."""
    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = 'cancelled',
                updated_at = ?,
                queued_at = NULL,
                needs_human_reason = NULL,
                human_review = 'cancelled',
                human_review_note = ?,
                human_reviewed_at = ?
            WHERE id = ? AND status IN ('pending', 'failed')
        """, (cancelled_at, note, cancelled_at, task_id))
        connection.commit()
        return cursor.rowcount > 0


def edit_task(task_id, fields, edited_at):
    """Change title/description/model/project of a pending or failed task. True if done."""
    allowed = {k: v for k, v in fields.items()
               if k in ("title", "description", "model", "project")}
    if not allowed:
        return False
    assignments = ", ".join(f"{name} = ?" for name in allowed)
    with get_connection() as connection:
        cursor = connection.execute(f"""
            UPDATE tasks SET {assignments}, updated_at = ?
            WHERE id = ? AND status IN ('pending', 'failed')
        """, (*allowed.values(), edited_at, task_id))
        connection.commit()
        return cursor.rowcount > 0


def retry_task(task_id, retried_at):
    """Move a failed task with no pending human review back to pending. True if done."""
    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE tasks
            SET status = 'pending', updated_at = ?
            WHERE id = ? AND status = 'failed' AND needs_human_reason IS NULL
        """, (retried_at, task_id))
        connection.commit()
        return cursor.rowcount > 0


def set_execution_output(execution_id, output):
    """Replace the output of a completed execution. Returns True if saved."""
    if isinstance(execution_id, bool) or not isinstance(execution_id, int):
        return False
    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE agent_executions SET output = ?
            WHERE id = ? AND status = 'completed'
        """, (str(output), execution_id))
        connection.commit()
        return cursor.rowcount > 0


def fail_execution_and_task_plan(
    task_id, execution_id, failure_category, failure_code, error, updated_at
):
    """Atomically persist an orchestration failure and its Task/Plan state."""
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if execution_id is not None:
            execution_cursor = connection.execute("""
                UPDATE agent_executions
                SET status = 'failed', output = NULL, error = ?, finished_at = ?,
                    failure_category = ?, failure_code = ?
                WHERE id = ? AND task_id = ? AND status = 'running'
            """, (
                error, updated_at, failure_category, failure_code,
                execution_id, task_id,
            ))
            if execution_cursor.rowcount != 1:
                connection.rollback()
                raise RuntimeError("Execution failure state could not be persisted")

        task_cursor = connection.execute("""
            UPDATE tasks SET status = 'failed', updated_at = ?
            WHERE id = ? AND status = 'in_progress'
        """, (updated_at, task_id))
        if task_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Task failure state could not be persisted")

        plan_cursor = connection.execute("""
            UPDATE task_plans SET status = 'failed', updated_at = ?
            WHERE task_id = ? AND status = 'executing'
        """, (updated_at, task_id))
        if plan_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Plan failure state could not be persisted")

        revision_cursor = connection.execute("""
            UPDATE task_plan_revisions
            SET status = 'failed', updated_at = ?,
                failure_category = ?, failure_code = ?
            WHERE plan_id = (
                SELECT active_plan_id FROM task_plans WHERE task_id = ?
            ) AND status = 'executing'
        """, (updated_at, failure_category, failure_code, task_id))
        if revision_cursor.rowcount != 1:
            connection.rollback()
            raise RuntimeError("Active plan revision failure state could not be persisted")

        connection.commit()
        return True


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
