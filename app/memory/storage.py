
import sqlite3
from pathlib import Path

DB_PATH = Path("/app/data/office.db")


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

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

        connection.commit()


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