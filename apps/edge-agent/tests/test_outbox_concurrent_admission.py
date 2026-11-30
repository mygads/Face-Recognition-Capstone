"""Exercise overlapping agent writers to the same persisted queue."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from time import sleep
from uuid import UUID

import pytest
from test_outbox_retention import _payload

from presensi_edge_agent.outbox import EventOutbox, OutboxFullError


@pytest.mark.parametrize("same_event", [False, True])
def test_overlapping_admission(tmp_path: Path, same_event: bool) -> None:
    workers = 4
    boxes = [
        EventOutbox(tmp_path / "queue.sqlite", max_pending=1) for _ in range(workers)
    ]
    arrivals = Barrier(workers)
    payloads = [_payload() for _ in boxes]
    if same_event:
        payloads = [payloads[0]] * workers

    def enqueue(index: int) -> UUID | None:
        # Model a slow insert on the lab disk, without changing SQLite semantics.
        boxes[index]._db.set_trace_callback(
            lambda sql: sleep(0.05) if sql.startswith("INSERT INTO") else None
        )
        arrivals.wait(timeout=5)
        try:
            return boxes[index].enqueue(payloads[index])
        except OutboxFullError:
            return None

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            admitted = list(pool.map(enqueue, range(workers)))
        assert boxes[0].counts() == (1, 0)
        if same_event:
            assert admitted == [UUID(str(payloads[0]["event_id"]))] * workers
        else:
            assert sum(result is not None for result in admitted) == 1
    finally:
        for box in boxes:
            box.close()
