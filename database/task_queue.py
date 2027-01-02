# database/task_queue.py
# Provides persistence helpers for queued background tasks.

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from database.connections import get_task_connection

logger = logging.getLogger(__name__)

# The slowest tasks (images) take about 9 minutes. A task still RUNNING after
# this long belongs to a worker that died.
STALE_TASK_MINUTES = 30


def _format_utc(value: datetime) -> str:
    """Format a UTC datetime in database format."""
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _utc_now() -> str:
    """Return the current UTC timestamp in database format."""
    return _format_utc(datetime.now(UTC))


def enqueue_task(
    task_type: str,
    payload: dict[str, Any] | None = None,
) -> int:
    """Add a new task to the queue and return its ID."""
    payload_json = json.dumps(payload or {}, ensure_ascii=False)

    with get_task_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO task_queue (
                task_type,
                payload,
                status,
                created_at
            )
            VALUES (?, ?, 'PENDING', ?)
            """,
            (
                task_type,
                payload_json,
                _utc_now(),
            ),
        )

        task_id = cursor.lastrowid

    if task_id is None:
        raise RuntimeError("Failed to create queued task.")

    return task_id


def _fail_stale_tasks(connection: sqlite3.Connection) -> None:
    """
    Mark RUNNING tasks left behind by a dead worker as FAILED.

    The enqueue jobs queue the missing work again on their next run.
    """
    now = datetime.now(UTC)
    cutoff = _format_utc(now - timedelta(minutes=STALE_TASK_MINUTES))

    stale_tasks = connection.execute(
        """
        SELECT id, task_type, started_at
        FROM task_queue
        WHERE status = 'RUNNING'
          AND (started_at IS NULL OR started_at < ?)
        """,
        (cutoff,),
    ).fetchall()

    for task in stale_tasks:
        connection.execute(
            """
            UPDATE task_queue
            SET
                status = 'FAILED',
                last_error = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (
                f"Worker stopped: still RUNNING after {STALE_TASK_MINUTES} minutes.",
                _format_utc(now),
                task["id"],
            ),
        )

        logger.warning(
            "Task #%s of type '%s' was stuck since %s UTC: marked as FAILED.",
            task["id"],
            task["task_type"],
            task["started_at"],
        )


def claim_next_task() -> dict[str, Any] | None:
    """
    Atomically claim the next pending task.

    Only one task may be RUNNING at a time. Stale RUNNING tasks are failed
    first, so a dead worker cannot block the queue.
    """
    connection = get_task_connection()

    try:
        connection.execute("BEGIN IMMEDIATE")
        _fail_stale_tasks(connection)

        running_task = connection.execute(
            """
            SELECT id
            FROM task_queue
            WHERE status = 'RUNNING'
            LIMIT 1
            """
        ).fetchone()

        if running_task:
            connection.commit()
            return None

        task = connection.execute(
            """
            SELECT *
            FROM task_queue
            WHERE status = 'PENDING'
            ORDER BY id
            LIMIT 1
            """
        ).fetchone()

        if task is None:
            connection.commit()
            return None

        connection.execute(
            """
            UPDATE task_queue
            SET
                status = 'RUNNING',
                attempts = attempts + 1,
                started_at = ?,
                last_error = NULL
            WHERE id = ?
            """,
            (
                _utc_now(),
                task["id"],
            ),
        )

        connection.commit()

        claimed_task = connection.execute(
            """
            SELECT *
            FROM task_queue
            WHERE id = ?
            """,
            (task["id"],),
        ).fetchone()

        if claimed_task is None:
            raise RuntimeError(
                f"Claimed task {task['id']} could not be reloaded."
            )

        result = dict(claimed_task)
        result["payload"] = json.loads(result["payload"] or "{}")

        return result

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


def mark_task_completed(
    task_id: int,
    result: dict[str, Any] | None = None,
) -> None:
    """Mark a running task as completed and store its result."""
    result_json = json.dumps(result or {}, ensure_ascii=False)

    with get_task_connection() as connection:
        connection.execute(
            """
            UPDATE task_queue
            SET
                status = 'COMPLETED',
                result_json = ?,
                completed_at = ?,
                last_error = NULL
            WHERE id = ?
            """,
            (
                result_json,
                _utc_now(),
                task_id,
            ),
        )


def mark_task_failed(
    task_id: int,
    error: str,
) -> None:
    """Mark a running task as failed and store the error."""
    with get_task_connection() as connection:
        connection.execute(
            """
            UPDATE task_queue
            SET
                status = 'FAILED',
                last_error = ?,
                completed_at = ?
            WHERE id = ?
            """,
            (
                error,
                _utc_now(),
                task_id,
            ),
        )


def has_active_task(
    task_type: str,
    *,
    payload_values: dict[str, str | int],
) -> bool:
    """Return whether an active task matches the requested payload values."""
    conditions = []
    parameters: list[str | int] = [task_type]

    for key, value in payload_values.items():
        conditions.append("json_extract(payload, ?) = ?")
        parameters.extend((f"$.{key}", value))

    where_payload = " AND ".join(conditions)

    with get_task_connection() as connection:
        row = connection.execute(
            f"""
            SELECT 1
            FROM task_queue
            WHERE task_type = ?
              AND status IN ('PENDING', 'RUNNING')
              AND {where_payload}
            LIMIT 1
            """,
            parameters,
        ).fetchone()

    return row is not None


def has_active_task_type(task_type: str) -> bool:
    """Return whether an active task exists for the requested task type."""
    with get_task_connection() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM task_queue
            WHERE task_type = ?
              AND status IN ('PENDING', 'RUNNING')
            LIMIT 1
            """,
            (task_type,),
        ).fetchone()

    return row is not None