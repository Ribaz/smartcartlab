# tests/test_task_queue.py
# Checks that the task queue runs one task at a time and recovers from dead workers.

import threading
from datetime import UTC, datetime, timedelta

import pytest

from database import task_queue
from database.connections import get_task_connection
from database.schema_tasks import initialize_task_db


@pytest.fixture(autouse=True)
def schema():
    initialize_task_db()


def read(task_id):
    with get_task_connection() as connection:
        row = connection.execute("SELECT * FROM task_queue WHERE id = ?", (task_id,))
        return dict(row.fetchone())


def set_age(task_id, minutes):
    """Pretend that a task started some minutes ago."""
    started = datetime.now(UTC) - timedelta(minutes=minutes)
    with get_task_connection() as connection:
        connection.execute(
            "UPDATE task_queue SET started_at = ? WHERE id = ?",
            (started.strftime("%Y-%m-%d %H:%M:%S"), task_id),
        )


def test_an_empty_queue_has_nothing_to_claim():
    assert task_queue.claim_next_task() is None


def test_tasks_run_one_at_a_time_in_order():
    first = task_queue.enqueue_task("A", {"key": 1})
    second = task_queue.enqueue_task("B")

    task = task_queue.claim_next_task()
    assert (task["id"], task["payload"], task["attempts"]) == (first, {"key": 1}, 1)
    assert task_queue.claim_next_task() is None

    task_queue.mark_task_completed(first)
    assert task_queue.claim_next_task()["id"] == second


def test_a_failed_task_keeps_its_error():
    task_id = task_queue.enqueue_task("A")
    task_queue.claim_next_task()
    task_queue.mark_task_failed(task_id, "boom")
    assert (read(task_id)["status"], read(task_id)["last_error"]) == ("FAILED", "boom")


def test_a_slow_task_is_left_alone():
    task_id = task_queue.enqueue_task("A")
    task_queue.claim_next_task()
    set_age(task_id, task_queue.STALE_TASK_MINUTES - 1)
    assert task_queue.claim_next_task() is None
    assert read(task_id)["status"] == "RUNNING"


def test_a_dead_worker_does_not_block_the_queue():
    stuck = task_queue.enqueue_task("A")
    waiting = task_queue.enqueue_task("B")
    task_queue.claim_next_task()
    set_age(stuck, task_queue.STALE_TASK_MINUTES + 1)
    assert task_queue.claim_next_task()["id"] == waiting
    assert read(stuck)["status"] == "FAILED"


def test_a_stuck_task_is_released_even_with_nothing_waiting():
    task_id = task_queue.enqueue_task("A", {"article_id": "x"})
    task_queue.claim_next_task()
    set_age(task_id, task_queue.STALE_TASK_MINUTES + 1)
    assert task_queue.claim_next_task() is None
    assert not task_queue.has_active_task("A", payload_values={"article_id": "x"})


def test_two_workers_never_get_the_same_task():
    for _ in range(5):
        task_queue.enqueue_task("A")

    claimed = []
    workers = [
        threading.Thread(target=lambda: claimed.append(task_queue.claim_next_task()))
        for _ in range(8)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert len(claimed) == 8
    assert len([task for task in claimed if task]) == 1
